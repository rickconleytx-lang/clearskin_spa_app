import ast
import base64
import json
import unittest

from pathlib import Path
from unittest.mock import MagicMock, patch

from psycopg2.extras import Json

from services.client_field_crypto import (
    ClientFieldCryptoError,
    generate_encryption_key,
)
from services.client_field_key_config import parse_client_field_key_config
from services.client_import_crypto import encrypt_import_payload
from services.client_import_metadata_crypto import (
    encrypt_import_metadata,
    decrypt_import_metadata,
)


class SyntheticImportError(Exception):
    pass


class AnalysisMetadataTests(unittest.TestCase):

    def setUp(self):

        self.conn = MagicMock()
        self.conn.autocommit = False
        self.cur = self.conn.cursor.return_value
        self.cur.rowcount = 1

        self.config = parse_client_field_key_config(
            json.dumps({
                "analysis-test": base64.urlsafe_b64encode(
                    generate_encryption_key()
                ).decode("ascii")
            }),
            "analysis-test",
        )

        self.scope = {
            "spa_id": 101,
            "business_unit_id": 401,
            "import_run_id": 301,
        }

        self.context = {
            **self.scope,
            "config": self.config,
        }

        self.run_metadata = {
            "source_filename": "Synthetic confidential.csv",
            "mapping_json": {"headers": ["First Name"]},
            "options_json": {},
        }

        self.row_metadata = {
            "validation_errors": [],
            "duplicate_details": {},
            "error_message": "SYNTHETIC_HISTORICAL_ERROR",
        }

        _, self.run_envelope = encrypt_import_metadata(
            self.run_metadata, **self.context
        )

        _, self.row_envelope = encrypt_import_metadata(
            self.row_metadata,
            source_row_number=2,
            **self.context,
        )

        _, source = encrypt_import_payload(
            {"values": ["Synthetic"]},
            source_row_number=2,
            column="source_data",
            **self.context,
        )

        _, mapped = encrypt_import_payload(
            {},
            source_row_number=2,
            column="mapped_data",
            **self.context,
        )

        self.locked_run = [
            "clients", "mapping", {}, {},
            "Protected client import",
            1, self.run_envelope, 12,
        ]

        self.stored_row = [
            2, source, 1, mapped,
            1, self.row_envelope, [], {}, None,
        ]

        self.cur.fetchone.side_effect = [
            ("clients", "mapping", {}, {}),
            self.locked_run,
        ]

        self.cur.fetchall.return_value = [
            self.stored_row
        ]

        self.mapping = [{
            "source_index": 0,
            "source_header": "First Name",
            "target_key": "first_name",
        }]

        self.validation = MagicMock(return_value={
            "valid": False,
            "data": {"first_name": "Synthetic"},
            "errors": ["SYNTHETIC_PRIVATE_VALIDATION"],
        })

        self.existing_client_matcher = MagicMock(
            return_value=[]
        )

        self.namespace = {
            "find_possible_client_duplicates":
                self.existing_client_matcher,
            "ImportServiceError": SyntheticImportError,
            "Json": Json,
            "get_db_connection": lambda: self.conn,
            "_client_import_mapping_config":
                lambda conn, cur: self.config,
            "get_import_profile": lambda entity_type: {
                "display_name": entity_type,
                "fields": [{
                    "key": "first_name",
                    "label": "First Name",
                    "required": True,
                }],
            },
            "apply_import_mapping":
                lambda *args, **kwargs: {},
            "validate_client_import_row": self.validation,
            "validate_income_import_row": self.validation,
            "validate_client_import_workspace_dropdowns":
                lambda *args, **kwargs: kwargs["prepared_rows"],
            "annotate_client_import_file_duplicates":
                lambda rows: rows,
            "validate_income_import_workspace_values":
                lambda *args, **kwargs: kwargs["prepared_rows"],
            "annotate_income_import_file_duplicates":
                lambda rows: rows,
            "annotate_income_import_existing_duplicates":
                lambda *args, **kwargs: kwargs["prepared_rows"],
        }

        names = {
            "analyze_import_run",
            "annotate_client_import_existing_duplicates",
            "_decrypt_client_import_metadata",
            "_encrypt_client_import_metadata",
            "_decrypt_client_import_mapping_payload",
            "_encrypt_client_import_mapped_data",
        }

        path = (
            Path(__file__).resolve().parents[1]
            / "services/import_service.py"
        )

        selected = [
            node for node in ast.parse(path.read_text()).body
            if isinstance(node, ast.FunctionDef)
            and node.name in names
        ]

        self.assertEqual(len(selected), len(names))

        exec(
            compile(
                ast.Module(body=selected, type_ignores=[]),
                str(path),
                "exec",
            ),
            self.namespace,
        )

    def analyze(self, expected="clients", revision=12):

        return self.namespace["analyze_import_run"](
            mapping=self.mapping,
            expected_entity_type=expected,
            **(
                {"expected_revision": revision}
                if expected == "clients" else {}
            ),
            **self.scope,
        )

    def updates(self):

        return [
            call.args
            for call in self.cur.execute.call_args_list
            if "UPDATE import_run" in call.args[0]
        ]

    def test_encrypted_analysis_updates(self):

        result = self.analyze()

        self.assertEqual(result["run_status"], "review")
        self.assertEqual(result["invalid_rows"], 1)

        row_update, run_update = self.updates()

        row_sql, row_params = row_update
        run_sql, run_params = run_update

        self.assertIn(
            "client_import_metadata = %s", row_sql
        )

        self.assertIn(
            "client_import_metadata = %s", run_sql
        )

        row = decrypt_import_metadata(
            row_params[4].adapted,
            storage_state=1,
            source_row_number=2,
            **self.context,
        )

        run = decrypt_import_metadata(
            run_params[0].adapted,
            storage_state=1,
            **self.context,
        )

        self.assertEqual(
            row["validation_errors"],
            ["SYNTHETIC_PRIVATE_VALIDATION"],
        )

        self.assertEqual(
            row["error_message"],
            "SYNTHETIC_HISTORICAL_ERROR",
        )

        self.assertEqual(
            row["duplicate_details"]["file"]["reasons"],
            [],
        )

        self.assertEqual(
            run["source_filename"],
            self.run_metadata["source_filename"],
        )

        self.assertEqual(
            run["mapping_json"]["selected"],
            self.mapping,
        )

        self.assertNotIn(
            "SYNTHETIC_PRIVATE",
            repr(row_params),
        )

        self.conn.commit.assert_called_once()

    def assert_existing_duplicate_analysis(
        self, strong, expected_type
    ):
        self.validation.return_value = {
            "valid": True,
            "data": {
                "first_name": "Synthetic",
                "last_name": "Duplicate",
                "email": "duplicate@example.invalid",
                "phone": "",
            },
            "errors": [],
        }

        self.existing_client_matcher.return_value = [{
            "client_id": 901,
            "strong_match": strong,
            "first_name": "SYNTHETIC_DUPLICATE_MATCH",
        }]

        result = self.analyze()

        self.existing_client_matcher.assert_called_once_with(
            cur=self.cur,
            spa_id=101,
            business_unit_id=401,
            first_name="Synthetic",
            last_name="Duplicate",
            phone="",
            email="duplicate@example.invalid",
        )

        self.assertEqual(result["run_status"], "review")
        self.assertEqual(result["valid_rows"], 1)
        self.assertEqual(result["invalid_rows"], 0)

        self.assertEqual(
            result["strong_duplicate_rows"],
            1 if strong else 0
        )

        self.assertEqual(
            result["possible_duplicate_rows"],
            0 if strong else 1
        )

        row_update, run_update = self.updates()

        row_sql, row_params = row_update

        self.assertIn(
            "client_import_metadata = %s",
            row_sql
        )

        row = decrypt_import_metadata(
            row_params[4].adapted,
            storage_state=1,
            source_row_number=2,
            **self.context,
        )

        existing_details = (
            row["duplicate_details"]['existing_psp']
        )

        self.assertEqual(
            existing_details["type"],
            expected_type
        )

        self.assertIn(
            "SYNTHETIC_DUPLICATE_MATCH",
            repr(existing_details)
        )

        self.assertNotIn(
            "SYNTHETIC_DUPLICATE_MATCH",
            repr(row_params)
        )

        self.conn.commit.assert_called_once()

    def test_existing_strong_duplicate_encrypted(self):
        self.assert_existing_duplicate_analysis(
            True, "strong"
        )

    def test_existing_possible_duplicate_encrypted(self):
        self.assert_existing_duplicate_analysis(
            False, "possible"
        )

    def test_wrong_run_metadata_state_rejected(self):

        self.locked_run[5] = 0

        with self.assertRaises(SyntheticImportError):
            self.analyze()

        self.assertEqual(self.updates(), [])
        self.conn.rollback.assert_called_once()

    def test_copied_row_metadata_rejected(self):

        _, self.stored_row[5] = encrypt_import_metadata(
            self.row_metadata,
            source_row_number=3,
            **self.context,
        )

        with self.assertRaises(SyntheticImportError):
            self.analyze()

        self.assertEqual(self.updates(), [])
        self.conn.commit.assert_not_called()
        self.conn.rollback.assert_called_once()

    def test_missing_client_workflow_rejected(self):

        with self.assertRaises(SyntheticImportError):
            self.analyze(expected=None)

        self.assertEqual(self.cur.execute.call_count, 1)
        self.assertEqual(self.updates(), [])

    def test_encryption_failure_rolls_back_analysis(self):

        with patch(
            "services.client_import_metadata_crypto."
            "encrypt_import_metadata",
            side_effect=ClientFieldCryptoError(
                "SYNTHETIC_PRIVATE_FAILURE"
            ),
        ):

            with self.assertRaises(
                SyntheticImportError
            ) as captured:

                self.analyze()

        self.assertNotIn(
            "SYNTHETIC_PRIVATE_FAILURE",
            str(captured.exception),
        )

        self.conn.commit.assert_not_called()
        self.conn.rollback.assert_called_once()

    def test_non_client_analysis_preserved(self):

        self.cur.fetchone.side_effect = [
            (
                "income", "mapping",
                {"headers": ["Amount"]},
                {},
            ),
        ]

        self.cur.fetchall.return_value = [
            (2, {"values": ["50"]}),
        ]

        result = self.analyze(expected=None)

        self.assertEqual(result["entity_type"], "income")

        for statement, params in self.updates():

            self.assertNotIn(
                "client_import_metadata",
                statement,
            )

        self.conn.commit.assert_called_once()


    def assert_analysis_revision_rejected(self, revision):

        self.conn.reset_mock()

        self.cur.fetchone.side_effect = [
            ("clients", "mapping", {}, {}),
            self.locked_run,
        ]

        with self.assertRaises(SyntheticImportError):

            self.analyze(revision=revision)

        self.conn.commit.assert_not_called()
        self.conn.rollback.assert_called_once()
        self.cur.fetchall.assert_not_called()

        for sql_call in self.cur.execute.call_args_list:

            statement = sql_call.args[0]

            for forbidden in (
                "FROM import_run_rows",
                "UPDATE import_run_rows",
                "UPDATE import_runs",
                "INSERT INTO clients",
                "INSERT INTO client_health_profile",
            ):

                self.assertNotIn(forbidden, statement)

    def test_analysis_stale_revision_rejected(self):

        for revision in (11, 13):

            with self.subTest(revision=revision):

                self.assert_analysis_revision_rejected(
                    revision
                )

    def test_analysis_invalid_submitted_revision_rejected(self):

        for revision in (
            None, False, 0, -1, "12", 12.0,
            9223372036854775808,
        ):

            with self.subTest(revision=revision):

                self.assert_analysis_revision_rejected(
                    revision
                )

    def test_analysis_invalid_database_revision_rejected(self):

        for value in (
            None, False, 0, -1, "12",
            9223372036854775808,
        ):

            with self.subTest(database_revision=value):

                self.locked_run[-1] = value

                self.assert_analysis_revision_rejected(
                    12
                )


if __name__ == "__main__":
    unittest.main()
