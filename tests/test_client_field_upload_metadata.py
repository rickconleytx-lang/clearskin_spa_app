import ast
import base64
import hashlib
import json
import unittest

from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from psycopg2.extras import Json

from services.client_field_crypto import (
    ClientFieldCryptoError,
    generate_encryption_key,
)

from services.client_field_key_config import (
    parse_client_field_key_config,
)

from services.client_import_crypto import (
    decrypt_import_payload,
)

from services.client_import_metadata_crypto import (
    decrypt_import_metadata,
)


ROOT = Path(__file__).resolve().parents[1]


class SyntheticImportServiceError(Exception):
    pass


class ClientUploadMetadataTests(unittest.TestCase):

    def setUp(self):

        self.conn = MagicMock()
        self.conn.autocommit = False
        self.cur = self.conn.cursor.return_value
        self.cur.mogrify.return_value = (
            b"INSERT INTO synthetic_mock_rows VALUES (1)"
        )
        self.conn.closed = 0
        self.cur.closed = False
        self.cur.connection = self.conn

        self.config = parse_client_field_key_config(
            json.dumps({
                "upload-metadata-test":
                    base64.urlsafe_b64encode(
                        generate_encryption_key()
                    ).decode("ascii"),
            }),
            "upload-metadata-test",
        )

        self.context = {
            "spa_id": 101,
            "business_unit_id": 401,
            "import_run_id": 301,
            "config": self.config,
        }

        self.parsed = {
            "filename": "SYNTHETIC_PRIVATE_FILENAME.csv",
            "extension": "csv",
            "headers": ["SYNTHETIC_PRIVATE_HEADER"],
            "row_count": 1,
            "rows": [{
                "row_number": 2,
                "values": ["SYNTHETIC_PRIVATE_VALUE"],
            }],
        }

        self.mapping = [{
            "source_index": 0,
            "source_header": self.parsed["headers"][0],
            "target_key": "first_name",
        }]

        self.upload = SimpleNamespace(
            stream=BytesIO(b"Synthetic CSV content")
        )

        namespace = {
            "ImportServiceError": SyntheticImportServiceError,
            "hashlib": hashlib,
            "Json": Json,
            "get_db_connection": lambda: self.conn,
            "parse_import_upload": lambda uploaded, *, protected_client=False: self.parsed,
            "get_import_profile": lambda entity_type: {
                "entity_type": entity_type,
                "display_name": "Synthetic import",
            },
            "get_workspace_import_profile":
                lambda *args, **kwargs: {},
            "suggest_import_mapping":
                lambda *args, **kwargs: self.mapping,
        }

        source = (
            ROOT / "services/import_service.py"
        ).read_text()

        selected = [
            node for node in ast.parse(source).body
            if isinstance(node, ast.FunctionDef)
            and node.name == "create_import_run"
        ]

        self.assertEqual(len(selected), 1)

        exec(
            compile(
                ast.Module(
                    body=selected,
                    type_ignores=[],
                ),
                "<synthetic-upload-metadata>",
                "exec",
            ),
            namespace,
        )

        self.create = namespace["create_import_run"]

        readiness = patch(
            "services.client_field_readiness."
            "require_client_encryption_ready",
            return_value=self.config,
        )

        self.readiness = readiness.start()
        self.addCleanup(readiness.stop)

    def create_run(self, entity_type="clients"):

        self.cur.fetchone.side_effect = (
            [(True,), None, (301,), (301,)]
            if entity_type == "clients"
            else [None, (301,)]
        )

        return self.create(
            self.upload,
            spa_id=101,
            business_unit_id=401,
            entity_type=entity_type,
            requested_by=901,
            options={"synthetic_option": "Synthetic"},
        )

    def run_insert(self):

        matches = [
            call.args
            for call in self.cur.execute.call_args_list
            if (isinstance(call.args[0], str) and "INSERT INTO import_runs" in call.args[0])
        ]

        self.assertEqual(len(matches), 1)

        return matches[0]

    def test_run_metadata_encrypted_before_insert(self):

        result = self.create_run()

        statement, parameters = self.run_insert()

        self.assertIn(
            "Protected client import", statement
        )

        self.assertEqual(parameters[0], 301)

        self.assertNotIn(
            "SYNTHETIC_PRIVATE",
            repr(parameters),
        )

        recovered = decrypt_import_metadata(
            parameters[-1].adapted,
            storage_state=1,
            **self.context,
        )

        self.assertEqual(recovered, {
            "source_filename": self.parsed["filename"],
            "mapping_json": {
                "headers": self.parsed["headers"],
                "suggestions": self.mapping,
            },
            "options_json": {
                "synthetic_option": "Synthetic",
            },
        })

        self.assertEqual(
            result["filename"],
            self.parsed["filename"],
        )

        self.conn.commit.assert_called_once()

    def test_initial_row_payload_and_metadata_encrypted(self):

        self.create_run()

        statement, records = (
            self.staged_row_parameters()
        )

        self.assertIn(
            "client_import_metadata_state",
            statement,
        )

        self.assertEqual(len(records), 1)

        record = records[0]

        self.assertEqual(len(record), 9)
        self.assertEqual(record[:4], (301, 101, 401, 2))
        self.assertEqual(record[6:8], (1, 1))

        self.assertEqual(
            decrypt_import_payload(
                record[4].adapted,
                storage_state=1,
                source_row_number=2,
                column="source_data",
                **self.context,
            ),
            {"values": ["SYNTHETIC_PRIVATE_VALUE"]},
        )

        self.assertEqual(
            decrypt_import_payload(
                record[5].adapted,
                storage_state=1,
                source_row_number=2,
                column="mapped_data",
                **self.context,
            ),
            {},
        )

        self.assertEqual(
            decrypt_import_metadata(
                record[8].adapted,
                storage_state=1,
                source_row_number=2,
                **self.context,
            ),
            {
                "validation_errors": [],
                "duplicate_details": {},
                "error_message": None,
            },
        )

    def test_non_client_creation_preserved(self):

        self.create_run("income")

        statement, parameters = self.run_insert()

        self.assertNotIn(
            "client_import_metadata",
            statement,
        )

        self.assertIn(
            self.parsed["filename"],
            parameters,
        )

        self.readiness.assert_not_called()

        statement, records = (
            self.cur.executemany.call_args.args
        )

        self.assertEqual(len(records[0]), 5)

        self.conn.commit.assert_called_once()

    def test_metadata_encryption_failure_rolls_back(self):

        with patch(
            "services.client_import_metadata_crypto."
            "encrypt_import_metadata",
            side_effect=ClientFieldCryptoError(
                "SYNTHETIC_PRIVATE_ERROR"
            ),
        ):

            with self.assertRaises(
                SyntheticImportServiceError
            ) as captured:

                self.create_run()

        self.assertEqual(
            str(captured.exception),
            "Protected Client import could not be created.",
        )

        self.conn.rollback.assert_called_once()
        self.conn.commit.assert_not_called()
        self.cur.executemany.assert_not_called()
        self.cur.mogrify.assert_not_called()

        self.assertFalse(any(
            (isinstance(call.args[0], str) and "INSERT INTO import_runs" in call.args[0])
            for call in self.cur.execute.call_args_list
        ))

    def test_duplicate_upload_rejected_before_sequence_use(self):

        self.cur.fetchone.side_effect = [
            (True,),
            (299, "ready"),
        ]

        with self.assertRaises(
            SyntheticImportServiceError
        ):

            self.create(
                self.upload,
                spa_id=101,
                business_unit_id=401,
                entity_type="clients",
            )

        self.assertFalse(any(
            "nextval" in call.args[0]
            for call in self.cur.execute.call_args_list
        ))

        self.conn.rollback.assert_called_once()
        self.conn.commit.assert_not_called()


    def staged_row_parameters(self):

        calls = self.cur.mogrify.call_args_list

        self.assertTrue(calls)

        statements = [
            item.args[0] for item in calls
        ]

        self.assertTrue(
            all(
                statement == statements[0]
                for statement in statements
            )
        )

        records = [
            item.args[1] for item in calls
        ]

        self.cur.executemany.assert_not_called()

        self.assertTrue(
            any(
                item.args
                and isinstance(item.args[0], bytes)
                for item in self.cur.execute.call_args_list
            )
        )

        return statements[0], records



if __name__ == "__main__":
    unittest.main()
