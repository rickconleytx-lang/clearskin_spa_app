import ast
import base64
import json
import unittest

from decimal import Decimal, InvalidOperation
from pathlib import Path
from unittest.mock import MagicMock

from werkzeug.exceptions import Forbidden

from services.client_field_crypto import generate_encryption_key
from services.client_field_key_config import parse_client_field_key_config
from services.client_import_crypto import encrypt_import_payload
from services.client_import_metadata_crypto import encrypt_import_metadata


class SyntheticImportError(Exception):
    pass


class ReviewMetadataTests(unittest.TestCase):

    def setUp(self):

        self.conn = MagicMock()
        self.conn.autocommit = False
        self.cur = self.conn.cursor.return_value

        self.config = parse_client_field_key_config(
            json.dumps({
                "review-metadata-test":
                    base64.urlsafe_b64encode(
                        generate_encryption_key()
                    ).decode("ascii"),
            }),
            "review-metadata-test",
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
            "source_filename": "Synthetic confidential.xlsx",
            "mapping_json": {
                "headers": ["First Name", "Allergies"],
            },
            "options_json": {
                "synthetic_option": "Synthetic",
            },
        }

        self.row_metadata = {
            "validation_errors": [
                "Synthetic validation message",
            ],
            "duplicate_details": {
                "existing_psp": {
                    "matches": [{
                        "client_id": 202,
                        "name": "Synthetic Match",
                    }],
                },
            },
            "error_message": "Synthetic processing error",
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
            {"values": ["Synthetic", "Synthetic allergy"]},
            source_row_number=2,
            column="source_data",
            **self.context,
        )

        _, mapped = encrypt_import_payload(
            {
                "first_name": "Synthetic",
                "allergies": "Synthetic allergy",
            },
            source_row_number=2,
            column="mapped_data",
            **self.context,
        )

        self.run = [
            "clients", "review",
            "Protected client import",
            "xlsx", 100, {},
            1, 0, 1, 0, 0, 0, 0, 0,
            None, None, None, None,
            {}, 1, run_envelope, 12,
        ]

        self.row = [
            501, 2, source, mapped,
            "invalid", [], "none", {},
            "needs_review", "pending",
            None, None,
            1, 1, row_envelope,
        ]

        self.cur.fetchone.return_value = self.run
        self.cur.fetchall.return_value = [self.row]

        self.readiness = MagicMock(
            return_value=self.config
        )

        self.profile = MagicMock(return_value={
            "display_name": "Synthetic import",
            "fields": [],
        })

        self.namespace = {
            "ImportServiceError": SyntheticImportError,
            "Decimal": Decimal,
            "InvalidOperation": InvalidOperation,
            "get_db_connection": lambda: self.conn,
            "_client_import_mapping_config": self.readiness,
            "get_workspace_import_profile": self.profile,
        }

        names = {
            "get_import_run_records",
            "_decrypt_client_import_metadata",
            "_decrypt_client_import_mapping_payload",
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
                ast.Module(
                    body=selected,
                    type_ignores=[],
                ),
                str(path),
                "exec",
            ),
            self.namespace,
        )

    def read(self, authorize=None):

        if authorize is None:
            authorize = lambda metadata: None

        return self.namespace["get_import_run_records"](
            authorize_entity=authorize,
            **self.scope,
        )

    def test_authorized_metadata_recovered(self):

        result = self.read()

        self.assertEqual(
            result["filename"],
            self.run_metadata["source_filename"],
        )

        self.assertEqual(
            result["options"],
            self.run_metadata["options_json"],
        )

        self.assertEqual(len(result["records"]), 1)

        record = result["records"][0]

        for field in (
            "validation_errors",
            "duplicate_details",
            "error_message",
        ):

            self.assertEqual(
                record[field],
                self.row_metadata[field],
            )

        self.assertEqual(
            record["mapped_data"]["allergies"],
            "Synthetic allergy",
        )

        self.assertEqual(
            result["needs_review_rows"], 1
        )

        self.conn.close.assert_called_once()

    def test_denied_authorization_precedes_recovery(self):

        def deny(metadata):
            raise Forbidden()

        with self.assertRaises(Forbidden):
            self.read(authorize=deny)

        self.readiness.assert_not_called()
        self.profile.assert_not_called()
        self.cur.fetchall.assert_not_called()

    def test_copied_run_metadata_rejected(self):

        _, self.run[20] = encrypt_import_metadata(
            self.run_metadata,
            **{**self.context, "spa_id": 102},
        )

        with self.assertRaises(SyntheticImportError):
            self.read()

        self.profile.assert_not_called()
        self.cur.fetchall.assert_not_called()

    def test_copied_row_metadata_rejected(self):

        _, self.row[14] = encrypt_import_metadata(
            self.row_metadata,
            source_row_number=3,
            **self.context,
        )

        with self.assertRaises(SyntheticImportError):
            self.read()

        self.conn.close.assert_called_once()

    def test_plaintext_coexistence_rejected(self):

        for index, value in (
            (5, ["Unexpected validation plaintext"]),
            (7, {"match": "Unexpected plaintext"}),
            (11, "Unexpected processing plaintext"),
        ):

            original = self.row[index]

            with self.subTest(index=index):

                self.row[index] = value

                with self.assertRaises(SyntheticImportError):
                    self.read()

                self.row[index] = original

    def test_non_client_review_preserved(self):

        self.run[0] = "income"
        self.run[2] = "Synthetic income.csv"
        self.run[5] = {}
        self.run[19:21] = [0, None]

        self.row[2] = {"values": ["50"]}
        self.row[3] = {"amount": "50"}
        self.row[5] = ["Synthetic ordinary validation"]
        self.row[7] = {"match": "Synthetic ordinary match"}
        self.row[11] = "Synthetic ordinary error"

        self.cur.fetchall.return_value = [self.row[:12]]

        result = self.read()

        self.assertEqual(
            result["filename"], "Synthetic income.csv"
        )

        self.assertEqual(
            result["records"][0]["validation_errors"],
            ["Synthetic ordinary validation"],
        )

        self.assertEqual(
            result["records"][0]["duplicate_details"],
            {"match": "Synthetic ordinary match"},
        )

        self.assertEqual(
            result["records"][0]["error_message"],
            "Synthetic ordinary error",
        )

        self.assertNotIn(
            "client_import_revision", result
        )

        self.assertFalse(
            any(
                "FOR SHARE" in call.args[0]
                for call in self.cur.execute.call_args_list
            )
        )


        self.readiness.assert_not_called()


    def test_locked_parent_supersedes_initial_snapshot(self):

        initial = list(self.run)
        initial[1] = "mapping"
        initial[-1] = 11

        self.run[1] = "ready"
        self.run[-1] = 12

        self.cur.fetchone.side_effect = [
            initial,
            self.run,
        ]

        result = self.read()

        self.assertEqual(
            result["client_import_revision"], 12
        )

        self.assertEqual(
            result["run_status"], "ready"
        )

        queries = [
            call.args
            for call in self.cur.execute.call_args_list
        ]

        parent_queries = [
            (index, args)
            for index, args in enumerate(queries)
            if "FROM import_runs" in args[0]
        ]

        self.assertEqual(len(parent_queries), 2)

        self.assertNotIn(
            "FOR SHARE", parent_queries[0][1][0]
        )

        locked_index, locked_args = parent_queries[1]

        self.assertIn("FOR SHARE", locked_args[0])

        self.assertIn(
            "AND entity_type = 'clients'",
            locked_args[0],
        )

        self.assertEqual(
            locked_args[1],
            (301, 101, 401),
        )

        row_queries = [
            index
            for index, args in enumerate(queries)
            if "FROM import_run_rows" in args[0]
        ]

        self.assertTrue(row_queries)

        self.assertTrue(
            all(
                index > locked_index
                for index in row_queries
            )
        )

        self.conn.close.assert_called_once()

    def test_missing_locked_parent_rejected(self):

        self.cur.fetchone.side_effect = [
            self.run,
            None,
        ]

        with self.assertRaises(SyntheticImportError):

            self.read()

        self.profile.assert_not_called()
        self.cur.fetchall.assert_not_called()
        self.conn.close.assert_called_once()

    def test_invalid_locked_revision_rejected(self):

        for value in (
            None,
            False,
            0,
            -1,
            "12",
            9223372036854775808,
        ):

            with self.subTest(revision=value):

                self.run[-1] = value

                with self.assertRaises(SyntheticImportError):

                    self.read()

        self.profile.assert_not_called()
        self.cur.fetchall.assert_not_called()

    def test_autocommit_reader_rejected(self):

        self.conn.autocommit = True

        with self.assertRaises(SyntheticImportError):

            self.read()

        self.profile.assert_not_called()
        self.cur.fetchall.assert_not_called()
        self.conn.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
