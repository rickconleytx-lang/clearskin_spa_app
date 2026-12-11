"""Protected client field storage tests using synthetic data."""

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

from services.client_field_storage import (
    LEGACY_STORAGE_STATE,
    ENCRYPTED_STORAGE_STATE,
    get_protected_health_columns,
    encrypt_health_fields,
    decrypt_health_fields,
    migrate_legacy_health_fields,
)


class ClientFieldStorageTests(unittest.TestCase):

    def setUp(self):
        encoded = base64.urlsafe_b64encode(
            generate_encryption_key()
        ).decode("ascii")

        config = parse_client_field_key_config(
            json.dumps({"test-key": encoded}),
            "test-key",
        )

        self.context = {
            "spa_id": 101,
            "client_id": 202,
            "config": config,
        }

        self.values = {
            "allergies": "Synthetic allergy information",
            "medications": "Información de prueba",
        }

    def encrypt(self):
        return encrypt_health_fields(
            self.values,
            **self.context,
        )

    def test_registry_driven_columns(self):
        self.assertEqual(
            get_protected_health_columns(),
            frozenset({"allergies", "medications"}),
        )

    def test_complete_round_trip(self):
        state, encrypted = self.encrypt()

        self.assertEqual(
            state, ENCRYPTED_STORAGE_STATE
        )

        self.assertEqual(
            decrypt_health_fields(
                encrypted,
                storage_state=state,
                **self.context,
            ),
            self.values,
        )

    def test_both_values_encrypted(self):
        _, encrypted = self.encrypt()

        for column in self.values:
            self.assertNotEqual(
                self.values[column],
                encrypted[column],
            )

    def test_null_and_empty_preserved(self):
        values = {
            "allergies": None,
            "medications": "",
        }

        state, encrypted = encrypt_health_fields(
            values,
            **self.context,
        )

        self.assertIsNone(encrypted["allergies"])
        self.assertTrue(encrypted["medications"])

        self.assertEqual(
            decrypt_health_fields(
                encrypted,
                storage_state=state,
                **self.context,
            ),
            values,
        )

    def test_legacy_read_rejected(self):
        with self.assertRaises(ClientFieldCryptoError):
            decrypt_health_fields(
                self.values,
                storage_state=LEGACY_STORAGE_STATE,
                **self.context,
            )

    def test_explicit_legacy_migration(self):
        state, encrypted = migrate_legacy_health_fields(
            self.values,
            storage_state=LEGACY_STORAGE_STATE,
            **self.context,
        )

        self.assertEqual(
            decrypt_health_fields(
                encrypted,
                storage_state=state,
                **self.context,
            ),
            self.values,
        )

    def test_repeat_migration_rejected(self):
        state, encrypted = self.encrypt()

        with self.assertRaises(ClientFieldCryptoError):
            migrate_legacy_health_fields(
                encrypted,
                storage_state=state,
                **self.context,
            )

    def test_inconsistent_legacy_state_rejected(self):
        _, encrypted = self.encrypt()

        with self.assertRaises(ClientFieldCryptoError):
            migrate_legacy_health_fields(
                encrypted,
                storage_state=LEGACY_STORAGE_STATE,
                **self.context,
            )

    def test_unknown_state_rejected(self):
        _, encrypted = self.encrypt()

        for state in (None, True, -1, 2, "1"):
            with self.assertRaises(ClientFieldCryptoError):
                decrypt_health_fields(
                    encrypted,
                    storage_state=state,
                    **self.context,
                )

    def test_incomplete_field_collection_rejected(self):
        with self.assertRaises(ClientFieldCryptoError):
            encrypt_health_fields(
                {"allergies": "Synthetic value"},
                **self.context,
            )

    def test_unregistered_field_rejected(self):
        values = dict(self.values)
        values["notes1"] = "Synthetic note"

        with self.assertRaises(ClientFieldCryptoError):
            encrypt_health_fields(
                values,
                **self.context,
            )

    def test_field_swap_rejected(self):
        state, encrypted = self.encrypt()

        encrypted["allergies"], encrypted["medications"] = (
            encrypted["medications"],
            encrypted["allergies"],
        )

        with self.assertRaises(ClientFieldCryptoError):
            decrypt_health_fields(
                encrypted,
                storage_state=state,
                **self.context,
            )

    def test_mixed_plaintext_and_ciphertext_rejected(self):
        state, encrypted = self.encrypt()
        encrypted["medications"] = "Unexpected plaintext"

        with self.assertRaises(ClientFieldCryptoError):
            decrypt_health_fields(
                encrypted,
                storage_state=state,
                **self.context,
            )

    def test_input_values_not_modified(self):
        original = dict(self.values)

        self.encrypt()

        self.assertEqual(self.values, original)


if __name__ == "__main__":
    unittest.main(verbosity=2)
