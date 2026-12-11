"""Standalone client field encryption tests."""

import base64
import importlib.util
import unittest
from pathlib import Path


source = (
    Path(__file__).resolve().parents[1]
    / "services"
    / "client_field_crypto.py"
)

spec = importlib.util.spec_from_file_location(
    "client_field_crypto", source
)

crypto = importlib.util.module_from_spec(spec)
spec.loader.exec_module(crypto)


class ClientFieldCryptoTests(unittest.TestCase):

    def setUp(self):
        self.keys = {
            "test-key-1": crypto.generate_encryption_key(),
            "test-key-2": crypto.generate_encryption_key(),
        }

        self.context = {
            "spa_id": 101,
            "client_id": 202,
            "field_id": "client_health_profile.allergies",
            "keyring": self.keys,
        }

    def encrypt(self, value, key_id="test-key-1"):
        return crypto.encrypt_client_field(
            value,
            key_id=key_id,
            **self.context,
        )

    def decrypt(self, value, **changes):
        context = dict(self.context)
        context.update(changes)

        return crypto.decrypt_client_field(
            value,
            **context,
        )

    def test_round_trip(self):
        value = "Synthetic allergy information"
        encrypted = self.encrypt(value)

        self.assertNotEqual(value, encrypted)
        self.assertEqual(self.decrypt(encrypted), value)

    def test_unicode_and_multiline(self):
        value = "Información de prueba\nSecond line"
        self.assertEqual(
            self.decrypt(self.encrypt(value)), value
        )

    def test_whitespace_preserved(self):
        value = "  Synthetic text  "
        self.assertEqual(
            self.decrypt(self.encrypt(value)), value
        )

    def test_null_preserved(self):
        self.assertIsNone(self.encrypt(None))
        self.assertIsNone(self.decrypt(None))

    def test_empty_text_encrypted(self):
        encrypted = self.encrypt("")

        self.assertTrue(encrypted)
        self.assertEqual(self.decrypt(encrypted), "")

    def test_random_nonce(self):
        self.assertNotEqual(
            self.encrypt("Same value"),
            self.encrypt("Same value"),
        )

    def test_wrong_business_rejected(self):
        with self.assertRaises(crypto.ClientFieldCryptoError):
            self.decrypt(self.encrypt("Test"), spa_id=999)

    def test_wrong_client_rejected(self):
        with self.assertRaises(crypto.ClientFieldCryptoError):
            self.decrypt(self.encrypt("Test"), client_id=999)

    def test_wrong_field_rejected(self):
        with self.assertRaises(crypto.ClientFieldCryptoError):
            self.decrypt(
                self.encrypt("Test"),
                field_id="client_health_profile.medications",
            )

    def test_wrong_key_rejected(self):
        with self.assertRaises(crypto.ClientFieldCryptoError):
            self.decrypt(
                self.encrypt("Test"),
                keyring={
                    "test-key-1": self.keys["test-key-2"]
                },
            )

    def test_missing_key_rejected(self):
        with self.assertRaises(crypto.ClientFieldCryptoError):
            self.decrypt(self.encrypt("Test"), keyring={})

    def test_missing_write_key_rejected(self):
        with self.assertRaises(crypto.ClientFieldCryptoError):
            self.encrypt("Test", key_id="missing-key")

    def test_tampering_rejected(self):
        parts = self.encrypt("Test").split(".")

        data = bytearray(
            base64.urlsafe_b64decode(parts[3])
        )

        data[-1] ^= 1

        parts[3] = base64.urlsafe_b64encode(data).decode("ascii")

        with self.assertRaises(crypto.ClientFieldCryptoError):
            self.decrypt(".".join(parts))

    def test_plaintext_rejected(self):
        with self.assertRaises(crypto.ClientFieldCryptoError):
            self.decrypt("Legacy plaintext")

    def test_unknown_version_rejected(self):
        encrypted = self.encrypt("Test")
        altered = encrypted.replace("pspcf1.", "pspcf9.", 1)

        with self.assertRaises(crypto.ClientFieldCryptoError):
            self.decrypt(altered)

    def test_invalid_context_rejected(self):
        with self.assertRaises(crypto.ClientFieldCryptoError):
            self.decrypt(self.encrypt("Test"), spa_id=True)

    def test_invalid_type_rejected(self):
        with self.assertRaises(crypto.ClientFieldCryptoError):
            self.encrypt(123)

    def test_key_versioning(self):
        old = self.encrypt("Old value", "test-key-1")
        new = self.encrypt("New value", "test-key-2")

        self.assertEqual(self.decrypt(old), "Old value")
        self.assertEqual(self.decrypt(new), "New value")

    def test_key_identifier_binding(self):
        encrypted = self.encrypt("Test")
        altered = encrypted.replace(
            ".test-key-1.", ".test-key-2.", 1
        )

        with self.assertRaises(crypto.ClientFieldCryptoError):
            self.decrypt(
                altered,
                keyring={
                    "test-key-2": self.keys["test-key-1"]
                },
            )

    def test_key_encoding(self):
        key = self.keys["test-key-1"]

        encoded = base64.urlsafe_b64encode(key).decode("ascii")

        self.assertEqual(
            crypto.decode_encryption_key(encoded), key
        )

    def test_invalid_key_length(self):
        encoded = base64.urlsafe_b64encode(
            b"invalid"
        ).decode("ascii")

        with self.assertRaises(crypto.ClientFieldCryptoError):
            crypto.decode_encryption_key(encoded)

    def test_integrity_validation(self):
        encrypted = self.encrypt("Test")

        self.assertTrue(
            crypto.validate_encrypted_client_field(
                encrypted,
                **self.context,
            )
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
