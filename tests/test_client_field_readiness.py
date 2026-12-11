"""Readiness guard tests using synthetic keys and mock cursors."""

import base64
import json
import unittest

from unittest.mock import Mock

from services.client_field_crypto import (
    ClientFieldCryptoError,
    generate_encryption_key,
)

from services.client_field_key_config import (
    KEYRING_ENV,
    ACTIVE_KEY_ID_ENV,
)

from services.client_field_readiness import (
    require_client_encryption_ready,
)


class ClientFieldReadinessTests(unittest.TestCase):

    def setUp(self):

        self.environ = {
            KEYRING_ENV: json.dumps({
                "test-v1": base64.urlsafe_b64encode(
                    generate_encryption_key()
                ).decode("ascii"),
            }),
            ACTIVE_KEY_ID_ENV: "test-v1",
        }

        self.cur = Mock(
            spec=["execute", "fetchone"]
        )

        self.cur.fetchone.return_value = (True,)

    def test_ready_database_accepted(self):

        config = require_client_encryption_ready(
            self.cur,
            self.environ,
        )

        self.assertEqual(
            config.active_key_id,
            "test-v1",
        )

        self.cur.execute.assert_called_once()
        self.cur.fetchone.assert_called_once()

    def test_unready_database_rejected(self):

        for result in (
            (False,),
            (None,),
            (1,),
            None,
            (),
            (True, True),
        ):

            with self.subTest(result=result):

                self.cur.fetchone.return_value = result

                with self.assertRaises(
                    ClientFieldCryptoError
                ):
                    require_client_encryption_ready(
                        self.cur,
                        self.environ,
                    )

    def test_database_execute_error_sanitized(self):

        self.cur.execute.side_effect = RuntimeError(
            "SYNTHETIC_PRIVATE_DATABASE_DETAIL"
        )

        with self.assertRaises(
            ClientFieldCryptoError
        ) as result:
            require_client_encryption_ready(
                self.cur,
                self.environ,
            )

        self.assertNotIn(
            "SYNTHETIC_PRIVATE_DATABASE_DETAIL",
            str(result.exception),
        )

        self.cur.fetchone.assert_not_called()

    def test_database_fetch_error_sanitized(self):

        self.cur.fetchone.side_effect = RuntimeError(
            "SYNTHETIC_PRIVATE_FETCH_DETAIL"
        )

        with self.assertRaises(
            ClientFieldCryptoError
        ) as result:
            require_client_encryption_ready(
                self.cur,
                self.environ,
            )

        self.assertNotIn(
            "SYNTHETIC_PRIVATE_FETCH_DETAIL",
            str(result.exception),
        )

    def test_missing_configuration_blocks_database_query(self):

        with self.assertRaises(ClientFieldCryptoError):
            require_client_encryption_ready(
                self.cur,
                {},
            )

        self.cur.execute.assert_not_called()

    def test_invalid_configuration_blocks_database_query(self):

        self.environ[KEYRING_ENV] = "invalid-json"

        with self.assertRaises(ClientFieldCryptoError):
            require_client_encryption_ready(
                self.cur,
                self.environ,
            )

        self.cur.execute.assert_not_called()

    def test_required_database_checks_present(self):

        require_client_encryption_ready(
            self.cur,
            self.environ,
        )

        sql = self.cur.execute.call_args.args[0]

        for expected in (
            "chk_client_field_storage_state",
            "chk_client_field_storage_format",
            "chk_client_field_encryption_active",
            "chk_client_import_storage_state",
            "chk_client_import_storage_format",
            "trg_psp_encrypted_health_identity",
            "trg_psp_client_import_run_identity",
            "trg_psp_client_import_storage",
            "convalidated",
            "conenforced",
            "tgenabled",
            "session_replication_role",
        ):

            self.assertIn(expected, sql)


    def test_metadata_readiness_checks_present(self):

        from services.client_field_readiness import (
            _READINESS_SQL,
        )

        for name in (
            "chk_client_import_run_metadata_state",
            "chk_client_import_run_metadata_format",
            "chk_client_import_run_metadata_active",
            "chk_client_import_row_metadata_state",
            "chk_client_import_row_metadata_format",
            "chk_client_import_row_metadata_active",
        ):

            self.assertIn(name, _READINESS_SQL)

        self.assertIn("c.convalidated", _READINESS_SQL)
        self.assertIn("c.conenforced", _READINESS_SQL)


if __name__ == "__main__":
    unittest.main(verbosity=2)
