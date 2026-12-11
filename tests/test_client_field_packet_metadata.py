import ast
import base64
import json
import unittest

from pathlib import Path
from unittest.mock import MagicMock, patch

from psycopg2 import IntegrityError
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


class PacketMetadataTests(unittest.TestCase):

    def setUp(self):

        self.conn = MagicMock()
        self.conn.autocommit = False
        self.cur = self.conn.cursor.return_value
        self.cur.rowcount = 1

        self.config = parse_client_field_key_config(
            json.dumps({
                "packet-metadata-test":
                    base64.urlsafe_b64encode(
                        generate_encryption_key()
                    ).decode("ascii"),
            }),
            "packet-metadata-test",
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

        _, envelope = encrypt_import_metadata(
            {
                "source_filename": "Synthetic.csv",
                "mapping_json": {},
                "options_json": {},
            },
            **self.context,
        )

        self.run = [
            "clients", "ready",
            "Protected client import",
            {}, {}, 1, envelope, 12,
        ]

        self.row_metadata = {
            "validation_errors": [],
            "duplicate_details": {
                "file": {"type": "possible"},
            },
            "error_message": "Synthetic previous error",
        }

        self.row = self.make_row(501, 2)

        self.cur.fetchall.return_value = [self.row]

        self.cur.fetchone.side_effect = [
            self.run, (0,), (0,), (701,),
            (1, 0, 0, 0),
        ]

        self.defaults = {
            "ok_to_call": False,
            "ok_to_text": False,
            "ok_to_email": False,
            "sms_opt_in": False,
            "sms_opt_out": False,
            "email_opt_in": False,
            "email_opt_out": False,
            "sms_marketing_status": "opt_out",
            "email_marketing_status": "not_set",
            "sms_consent_timestamp": None,
            "email_consent_timestamp": None,
        }

        namespace = {
            "ImportServiceError": SyntheticImportError,
            "Json": Json,
            "CLIENT_IMPORT_PACKET_SIZE": 50,
            "CLIENT_IMPORT_PACKET_MAX_ROWS": 50,
            "CLIENT_IMPORT_COMMUNICATION_DEFAULTS": self.defaults,
            "CLIENT_INFORMATION_IMPORT_FIELDS": [
                {"key": "allergies"},
                {"key": "medications"},
            ],
            "get_db_connection": lambda: self.conn,
            "_client_import_mapping_config":
                lambda conn, cur: self.config,
        }

        names = {
            "process_client_import_packet",
            "_decrypt_client_import_metadata",
            "_encrypt_client_import_metadata",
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
                ast.Module(body=selected, type_ignores=[]),
                str(path),
                "exec",
            ),
            namespace,
        )

        self.process = namespace[
            "process_client_import_packet"
        ]

    def make_row(self, row_id, number):

        scope = {
            **self.context,
            "source_row_number": number,
        }

        _, source = encrypt_import_payload(
            {"values": ["Synthetic", "Synthetic allergy"]},
            column="source_data",
            **scope,
        )

        _, mapped = encrypt_import_payload(
            {
                "first_name": "Synthetic",
                "last_name": "Client",
                "allergies": "Synthetic allergy",
            },
            column="mapped_data",
            **scope,
        )

        _, metadata = encrypt_import_metadata(
            self.row_metadata,
            **scope,
        )

        return [
            row_id, number, mapped, source,
            1, 1, metadata, [], {}, None,
        ]

    def statements(self, term):

        return [
            call.args
            for call in self.cur.execute.call_args_list
            if term in call.args[0]
        ]

    def recover(self, envelope):

        return decrypt_import_metadata(
            envelope.adapted,
            storage_state=1,
            source_row_number=2,
            **self.context,
        )

    def assert_packet_rollback(self):

        self.conn.commit.assert_not_called()
        self.conn.rollback.assert_called_once()
        self.assertEqual(
            self.statements("SET import_status = 'error'"),
            [],
        )

    def test_success_clears_encrypted_error(self):

        result = self.process(expected_revision=12, **self.scope)

        self.assertEqual(result["run_status"], "completed")

        statement, parameters = self.statements(
            "SET import_status = 'imported'"
        )[0]

        metadata = self.recover(parameters[1])

        self.assertIsNone(metadata["error_message"])

        self.assertEqual(
            metadata["duplicate_details"],
            self.row_metadata["duplicate_details"],
        )

        self.assertIn("error_message = NULL", statement)

        self.assertNotIn(
            "Synthetic allergy",
            repr(self.statements(
                "INSERT INTO client_health_profile"
            )[0][1]),
        )

        self.conn.commit.assert_called_once()

    def test_ordinary_insert_error_encrypted(self):

        def execute(statement, *args):
            if "INSERT INTO clients" in statement:
                raise IntegrityError("Synthetic private database error")

        self.cur.execute.side_effect = execute

        self.cur.fetchone.side_effect = [
            self.run, (0,), (0,),
            (0, 0, 1, 0),
        ]

        result = self.process(expected_revision=12, **self.scope)

        self.assertEqual(result["run_status"], "failed")

        statement, parameters = self.statements(
            "SET import_status = 'error'"
        )[0]

        metadata = self.recover(parameters[0])

        self.assertEqual(
            metadata["error_message"],
            "Client record could not be imported. Review the source data.",
        )

        self.assertEqual(
            metadata["duplicate_details"],
            self.row_metadata["duplicate_details"],
        )

        self.assertNotIn(
            "Synthetic private database error",
            repr(parameters),
        )

        self.assertIn("error_message = NULL", statement)

        self.assertEqual(
            len(self.statements("ROLLBACK TO SAVEPOINT")),
            1,
        )

        self.conn.commit.assert_called_once()

    def test_copied_second_row_metadata_rejects_packet(self):

        second = self.make_row(502, 3)
        second[6] = self.row[6]

        self.cur.fetchall.return_value = [
            self.row, second,
        ]

        with self.assertRaises(SyntheticImportError):
            self.process(expected_revision=12, **self.scope)

        self.assertEqual(
            self.statements("INSERT INTO clients"), []
        )

        self.assert_packet_rollback()

    def test_wrong_run_metadata_rejects_packet(self):

        self.run[6] = {
            "psp_encrypted_metadata": "invalid",
        }

        with self.assertRaises(SyntheticImportError):
            self.process(expected_revision=12, **self.scope)

        self.assertEqual(
            self.statements("INSERT INTO clients"), []
        )

        self.assert_packet_rollback()

    def test_health_encryption_failure_rolls_back_packet(self):

        with patch(
            "services.client_field_storage.encrypt_health_fields",
            side_effect=ClientFieldCryptoError(
                "Synthetic private encryption failure"
            ),
        ):

            with self.assertRaises(SyntheticImportError):
                self.process(expected_revision=12, **self.scope)

        self.assert_packet_rollback()

    def test_metadata_encryption_failure_rolls_back_packet(self):

        with patch(
            "services.client_import_metadata_crypto."
            "encrypt_import_metadata",
            side_effect=ClientFieldCryptoError(
                "Synthetic private metadata failure"
            ),
        ):

            with self.assertRaises(SyntheticImportError):
                self.process(expected_revision=12, **self.scope)

        self.assert_packet_rollback()

    def test_completed_run_remains_idempotent(self):

        self.run[1] = "completed"

        self.cur.fetchone.side_effect = [
            self.run,
            (1, 1, 0, 0),
        ]

        result = self.process(expected_revision=12, **self.scope)

        self.assertEqual(result["run_status"], "completed")
        self.assertEqual(result["processed_this_packet"], 0)

        self.assertEqual(
            self.statements("INSERT INTO clients"), []
        )

        self.conn.commit.assert_not_called()


    def assert_packet_revision_rejected(self, revision):

        self.conn.reset_mock()

        self.cur.fetchone.side_effect = [self.run]

        with self.assertRaises(SyntheticImportError):

            self.process(expected_revision=revision, **self.scope)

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

    def test_packet_stale_revision_rejected(self):

        for revision in (11, 13):

            with self.subTest(revision=revision):

                self.assert_packet_revision_rejected(
                    revision
                )

    def test_packet_invalid_submitted_revision_rejected(self):

        for revision in (
            None, False, 0, -1, "12", 12.0,
            9223372036854775808,
        ):

            with self.subTest(revision=revision):

                self.assert_packet_revision_rejected(
                    revision
                )

    def test_packet_invalid_database_revision_rejected(self):

        for value in (
            None, False, 0, -1, "12",
            9223372036854775808,
        ):

            with self.subTest(database_revision=value):

                self.run[-1] = value

                self.assert_packet_revision_rejected(
                    12
                )


    def test_completed_packet_stale_revision_rejected(self):

        self.run[1] = "completed"

        self.assert_packet_revision_rejected(11)


if __name__ == "__main__":
    unittest.main()
