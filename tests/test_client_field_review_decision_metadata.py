import ast
import base64
import json
import unittest

from pathlib import Path
from unittest.mock import MagicMock

from services.client_field_crypto import generate_encryption_key
from services.client_field_key_config import parse_client_field_key_config
from services.client_import_crypto import encrypt_import_payload
from services.client_import_metadata_crypto import encrypt_import_metadata


class SyntheticImportError(Exception):
    pass


class ReviewDecisionMetadataTests(unittest.TestCase):

    def setUp(self):

        self.conn = MagicMock()
        self.conn.autocommit = False
        self.cur = self.conn.cursor.return_value
        self.cur.rowcount = 1

        self.scope = {
            "spa_id": 101,
            "business_unit_id": 401,
            "import_run_id": 301,
        }

        self.config = parse_client_field_key_config(
            json.dumps({
                "review-decision-test":
                    base64.urlsafe_b64encode(
                        generate_encryption_key()
                    ).decode("ascii")
            }),
            "review-decision-test",
        )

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
            "duplicate_details": {
                "file": {"type": "possible"}
            },
            "error_message": None,
        }

        _, run_envelope = encrypt_import_metadata(
            self.run_metadata,
            **self.context,
        )

        _, row_envelope = encrypt_import_metadata(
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
            {"first_name": "Synthetic"},
            source_row_number=2,
            column="mapped_data",
            **self.context,
        )

        self.run = [
            "clients", "review",
            "Protected client import",
            {}, {}, 1, run_envelope, 12,
        ]

        self.row = [
            "valid", "possible", "needs_review", "pending",
            2, source, mapped, 1, 1, row_envelope,
            [], {}, None,
        ]

        namespace = {
            "ImportServiceError": SyntheticImportError,
            "get_db_connection": lambda: self.conn,
            "_client_import_mapping_config":
                lambda conn, cur: self.config,
        }

        names = {
            "update_client_import_review_decision",
            "discard_client_import_review_rows",
            "_decrypt_client_import_metadata",
            "_decrypt_client_import_mapping_payload",
        }

        source_path = (
            Path(__file__).resolve().parents[1]
            / "services/import_service.py"
        )

        selected = [
            node
            for node in ast.parse(source_path.read_text()).body
            if isinstance(node, ast.FunctionDef)
            and node.name in names
        ]

        self.assertEqual(len(selected), len(names))

        exec(
            compile(
                ast.Module(body=selected, type_ignores=[]),
                str(source_path),
                "exec",
            ),
            namespace,
        )

        self.single_function = namespace[
            "update_client_import_review_decision"
        ]

        self.bulk_function = namespace[
            "discard_client_import_review_rows"
        ]

    def single(self, decision="approved", revision=12):

        self.cur.fetchone.side_effect = [
            self.run, self.row, (0,)
        ]

        return self.single_function(
            import_run_row_id=501,
            decision=decision,
            expected_revision=revision,
            **self.scope,
        )

    def bulk(self, selected=None, revision=12):

        self.cur.fetchone.side_effect = [
            self.run, (0,)
        ]

        return self.bulk_function(
            import_run_row_ids=selected,
            expected_revision=revision,
            **self.scope,
        )

    def updates(self):

        return [
            call.args
            for call in self.cur.execute.call_args_list
            if "UPDATE import_run" in call.args[0]
        ]

    def assert_no_writes(self):

        self.assertEqual(self.updates(), [])
        self.conn.commit.assert_not_called()
        self.conn.rollback.assert_called_once()

    def test_authenticated_approval_succeeds(self):

        result = self.single()

        self.assertEqual(
            result["review_decision"], "approved"
        )

        self.assertEqual(result["run_status"], "ready")

        statement, params = self.updates()[0]

        self.assertIn(
            "client_import_metadata_state = 1",
            statement,
        )

        self.assertEqual(params[0], "approved")

        self.conn.commit.assert_called_once()

    def test_copied_row_metadata_blocks_approval(self):

        _, self.row[9] = encrypt_import_metadata(
            self.row_metadata,
            source_row_number=3,
            **self.context,
        )

        with self.assertRaises(SyntheticImportError):
            self.single()

        self.assert_no_writes()

    def test_copied_run_metadata_blocks_review(self):

        _, self.run[6] = encrypt_import_metadata(
            self.run_metadata,
            **{**self.context, "spa_id": 102},
        )

        with self.assertRaises(SyntheticImportError):
            self.single()

        self.assert_no_writes()

    def test_invalid_metadata_state_blocks_review(self):

        self.row[8] = 0

        with self.assertRaises(SyntheticImportError):
            self.single()

        self.assert_no_writes()

    def test_discard_preserves_row_evidence(self):

        result = self.single("discard")

        self.assertEqual(
            result["review_decision"], "discard"
        )

        statement, params = self.updates()[0]

        self.assertNotIn(
            "client_import_metadata =",
            statement,
        )

        self.assertNotIn("mapped_data =", statement)
        self.assertNotIn("source_data =", statement)

        self.conn.commit.assert_called_once()

    def test_bulk_discard_requires_protected_state(self):

        for selected in (None, [501]):

            with self.subTest(selected=selected):

                self.cur.reset_mock()
                self.conn.reset_mock()

                result = self.bulk(selected)

                self.assertEqual(
                    result["discarded_rows"], 1
                )

                statement, params = self.updates()[0]

                self.assertIn(
                    "client_import_metadata_state = 1",
                    statement,
                )

                self.assertIn(
                    "client_import_storage_state = 1",
                    statement,
                )

                self.assertNotIn(
                    "client_import_metadata =",
                    statement,
                )

                self.conn.commit.assert_called_once()

    def test_corrupted_run_metadata_blocks_bulk_discard(self):

        self.run[6] = {
            "psp_encrypted_metadata": "invalid"
        }

        with self.assertRaises(SyntheticImportError):
            self.bulk()

        self.assert_no_writes()


    def assert_single_revision_rejected(self, revision):

        self.conn.reset_mock()

        self.cur.fetchone.side_effect = None

        with self.assertRaises(SyntheticImportError):

            self.single(revision=revision)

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

    def test_single_stale_revision_rejected(self):

        for revision in (11, 13):

            with self.subTest(revision=revision):

                self.assert_single_revision_rejected(
                    revision
                )

    def test_single_invalid_submitted_revision_rejected(self):

        for revision in (
            None, False, 0, -1, "12", 12.0,
            9223372036854775808,
        ):

            with self.subTest(revision=revision):

                self.assert_single_revision_rejected(
                    revision
                )

    def test_single_invalid_database_revision_rejected(self):

        for value in (
            None, False, 0, -1, "12",
            9223372036854775808,
        ):

            with self.subTest(database_revision=value):

                self.run[-1] = value

                self.assert_single_revision_rejected(
                    12
                )


    def assert_bulk_revision_rejected(self, revision):

        self.conn.reset_mock()

        self.cur.fetchone.side_effect = None

        with self.assertRaises(SyntheticImportError):

            self.bulk(revision=revision)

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

    def test_bulk_stale_revision_rejected(self):

        for revision in (11, 13):

            with self.subTest(revision=revision):

                self.assert_bulk_revision_rejected(
                    revision
                )

    def test_bulk_invalid_submitted_revision_rejected(self):

        for revision in (
            None, False, 0, -1, "12", 12.0,
            9223372036854775808,
        ):

            with self.subTest(revision=revision):

                self.assert_bulk_revision_rejected(
                    revision
                )

    def test_bulk_invalid_database_revision_rejected(self):

        for value in (
            None, False, 0, -1, "12",
            9223372036854775808,
        ):

            with self.subTest(database_revision=value):

                self.run[-1] = value

                self.assert_bulk_revision_rejected(
                    12
                )


if __name__ == "__main__":
    unittest.main()
