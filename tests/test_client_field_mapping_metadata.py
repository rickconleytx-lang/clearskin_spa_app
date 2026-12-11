import ast
import base64
import json
import unittest

from pathlib import Path
from unittest.mock import MagicMock

from services.client_field_crypto import generate_encryption_key
from services.client_field_key_config import parse_client_field_key_config
from services.client_import_metadata_crypto import encrypt_import_metadata


class SyntheticImportError(Exception):
    pass


class MappingMetadataTests(unittest.TestCase):

    def setUp(self):

        self.conn = MagicMock()
        self.conn.autocommit = False
        self.cur = self.conn.cursor.return_value

        self.config = parse_client_field_key_config(
            json.dumps({
                "mapping-metadata-test":
                    base64.urlsafe_b64encode(
                        generate_encryption_key()
                    ).decode("ascii")
            }),
            "mapping-metadata-test",
        )

        self.scope = {
            "spa_id": 101,
            "business_unit_id": 401,
            "import_run_id": 301,
        }

        self.metadata = {
            "source_filename": "Synthetic private.csv",
            "mapping_json": {
                "headers": ["First Name", "Synthetic Header"],
                "suggestions": [{
                    "source_index": 0,
                    "source_header": "First Name",
                    "target_key": "first_name",
                }],
            },
            "options_json": {},
        }

        _, self.envelope = encrypt_import_metadata(
            self.metadata,
            config=self.config,
            **self.scope,
        )

        self.run = [
            "clients", "mapping",
            "Protected client import",
            "csv", 100, {}, {},
            1, 0, 0, 0, 0, 0, 0, 0, None,
            1, self.envelope, 12,
        ]

        self.cur.fetchone.return_value = self.run
        self.cur.fetchall.return_value = []

        self.profile = MagicMock(return_value={
            "display_name": "Synthetic",
            "fields": [],
        })

        self.namespace = {
            "ImportServiceError": SyntheticImportError,
            "get_db_connection": lambda: self.conn,
            "_client_import_mapping_config":
                lambda conn, cur: self.config,
            "get_workspace_import_profile": self.profile,
        }

        path = (
            Path(__file__).resolve().parents[1]
            / "services/import_service.py"
        )

        names = {
            "get_import_run_mapping_data",
            "_decrypt_client_import_metadata",
        }

        selected = [
            node for node in ast.parse(path.read_text()).body
            if isinstance(node, ast.FunctionDef)
            and node.name in names
        ]

        self.assertEqual(len(selected), 2)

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

    def read(self, entity_type="clients"):

        return self.namespace[
            "get_import_run_mapping_data"
        ](
            expected_entity_type=entity_type,
            **self.scope,
        )

    def test_authorized_mapping_metadata_recovered(self):

        result = self.read()

        self.assertEqual(
            result["filename"],
            self.metadata["source_filename"],
        )

        self.assertEqual(
            result["headers"],
            self.metadata["mapping_json"]["headers"],
        )

        self.assertEqual(
            result["mapping"],
            self.metadata["mapping_json"]["suggestions"],
        )

        self.assertEqual(result["preview_rows"], [])

        self.conn.close.assert_called_once()

    def test_missing_metadata_state_rejected(self):

        self.run[16] = 0

        with self.assertRaises(SyntheticImportError):
            self.read()

        self.profile.assert_not_called()

    def test_copied_metadata_rejected(self):

        _, self.run[17] = encrypt_import_metadata(
            self.metadata,
            config=self.config,
            **{**self.scope, "spa_id": 102},
        )

        with self.assertRaises(SyntheticImportError):
            self.read()

        self.profile.assert_not_called()

    def test_plaintext_coexistence_rejected(self):

        self.run[2] = "Unexpected plaintext.csv"

        with self.assertRaises(SyntheticImportError):
            self.read()

        self.profile.assert_not_called()

    def test_non_client_metadata_preserved(self):

        self.run[0] = "income"
        self.run[2] = "Synthetic income.csv"
        self.run[5] = {"headers": ["Amount"]}
        self.run[16:18] = [0, None]

        result = self.read("income")

        self.assertEqual(
            result["filename"], "Synthetic income.csv"
        )

        self.assertEqual(
            result["headers"], ["Amount"]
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
