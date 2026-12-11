"""Client import encryption tests using synthetic data only."""

import base64
import json
import unittest

from services.client_field_crypto import (
    ClientFieldCryptoError,
    generate_encryption_key,
)

from services.client_field_key_config import (
    parse_client_field_key_config,
)

from services.client_import_crypto import (
    LEGACY_IMPORT_STATE,
    ENCRYPTED_IMPORT_STATE,
    encrypt_import_payload,
    decrypt_import_payload,
    migrate_legacy_import_payload,
)


def test_config():
    encoded = base64.urlsafe_b64encode(
        generate_encryption_key()
    ).decode("ascii")

    return parse_client_field_key_config(
        json.dumps({"test-key": encoded}),
        "test-key",
    )


class ClientImportCryptoTests(unittest.TestCase):

    def setUp(self):
        self.context = {
            "spa_id": 101,
            "business_unit_id": 202,
            "import_run_id": 303,
            "source_row_number": 4,
            "column": "source_data",
            "config": test_config(),
        }

        self.payload = {
            "values": [
                "Synthetic client",
                "Información de prueba",
                None,
                "",
            ],
            "metadata": {
                "synthetic": True,
            },
        }

    def encrypt(self, **changes):
        context = dict(self.context)
        context.update(changes)

        return encrypt_import_payload(
            self.payload,
            **context,
        )

    def decrypt(self, envelope, **changes):
        context = dict(self.context)
        context.update(changes)

        return decrypt_import_payload(
            envelope,
            storage_state=ENCRYPTED_IMPORT_STATE,
            **context,
        )

    def test_source_payload_round_trip(self):
        state, envelope = self.encrypt()

        self.assertEqual(
            state, ENCRYPTED_IMPORT_STATE
        )

        self.assertEqual(
            self.decrypt(envelope),
            self.payload,
        )

    def test_mapped_payload_round_trip(self):
        _, envelope = self.encrypt(
            column="mapped_data"
        )

        self.assertEqual(
            self.decrypt(
                envelope,
                column="mapped_data",
            ),
            self.payload,
        )

    def test_empty_object_encrypted(self):
        state, envelope = encrypt_import_payload(
            {},
            **self.context,
        )

        self.assertEqual(
            state, ENCRYPTED_IMPORT_STATE
        )

        self.assertEqual(
            self.decrypt(envelope),
            {},
        )

    def test_no_plaintext_in_envelope(self):
        _, envelope = self.encrypt()

        self.assertEqual(
            set(envelope),
            {"psp_encrypted_payload"},
        )

        self.assertNotIn(
            "Synthetic client",
            json.dumps(envelope),
        )

    def test_wrong_context_rejected(self):
        _, envelope = self.encrypt()

        for changes in (
            {"spa_id": 999},
            {"business_unit_id": 999},
            {"import_run_id": 999},
            {"source_row_number": 99},
        ):
            with self.subTest(changes=changes):
                with self.assertRaises(
                    ClientFieldCryptoError
                ):
                    self.decrypt(envelope, **changes)

    def test_wrong_column_rejected(self):
        _, envelope = self.encrypt()

        with self.assertRaises(ClientFieldCryptoError):
            self.decrypt(
                envelope,
                column="mapped_data",
            )

    def test_wrong_key_rejected(self):
        _, envelope = self.encrypt()

        with self.assertRaises(ClientFieldCryptoError):
            self.decrypt(
                envelope,
                config=test_config(),
            )

    def test_tampering_rejected(self):
        _, envelope = self.encrypt()

        parts = envelope[
            "psp_encrypted_payload"
        ].split(".")

        data = bytearray(
            base64.urlsafe_b64decode(parts[3])
        )

        data[-1] ^= 1

        parts[3] = base64.urlsafe_b64encode(
            data
        ).decode("ascii")

        envelope["psp_encrypted_payload"] = ".".join(
            parts
        )

        with self.assertRaises(ClientFieldCryptoError):
            self.decrypt(envelope)

    def test_wrong_state_rejected(self):
        _, envelope = self.encrypt()

        for state in (0, None, True, "1", 2):
            with self.assertRaises(ClientFieldCryptoError):
                decrypt_import_payload(
                    envelope,
                    storage_state=state,
                    **self.context,
                )

    def test_plaintext_rejected(self):
        with self.assertRaises(ClientFieldCryptoError):
            self.decrypt(self.payload)

    def test_invalid_context_rejected(self):
        for changes in (
            {"spa_id": True},
            {"business_unit_id": 0},
            {"import_run_id": "303"},
            {"source_row_number": 1},
        ):
            with self.assertRaises(ClientFieldCryptoError):
                self.encrypt(**changes)

    def test_invalid_column_rejected(self):
        with self.assertRaises(ClientFieldCryptoError):
            self.encrypt(column="error_message")

    def test_invalid_payload_rejected(self):
        for payload in (
            None,
            [],
            "synthetic",
            {"invalid": float("nan")},
            {123: "synthetic"},
            {"invalid": object()},
        ):
            with self.assertRaises(ClientFieldCryptoError):
                encrypt_import_payload(
                    payload,
                    **self.context,
                )

    def test_explicit_legacy_migration(self):
        state, envelope = migrate_legacy_import_payload(
            self.payload,
            storage_state=LEGACY_IMPORT_STATE,
            **self.context,
        )

        self.assertEqual(
            state, ENCRYPTED_IMPORT_STATE
        )

        self.assertEqual(
            self.decrypt(envelope),
            self.payload,
        )

    def test_repeat_migration_rejected(self):
        state, envelope = self.encrypt()

        with self.assertRaises(ClientFieldCryptoError):
            migrate_legacy_import_payload(
                envelope,
                storage_state=state,
                **self.context,
            )

    def test_inconsistent_legacy_state_rejected(self):
        _, envelope = self.encrypt()

        with self.assertRaises(ClientFieldCryptoError):
            migrate_legacy_import_payload(
                envelope,
                storage_state=LEGACY_IMPORT_STATE,
                **self.context,
            )


if __name__ == "__main__":
    unittest.main(verbosity=2)
