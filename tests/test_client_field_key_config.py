"""Tests using temporary synthetic encryption keys only."""

import base64
import json
import unittest

from services.client_field_crypto import (
    ClientFieldCryptoError,
    generate_encryption_key,
    encrypt_client_field,
    decrypt_client_field,
)

from services.client_field_key_config import (
    parse_client_field_key_config,
)


class ClientFieldKeyConfigTests(unittest.TestCase):

    def setUp(self):
        self.keys = {
            "test-v1": base64.urlsafe_b64encode(
                generate_encryption_key()
            ).decode("ascii"),

            "test-v2": base64.urlsafe_b64encode(
                generate_encryption_key()
            ).decode("ascii"),
        }

    def config(self, active="test-v1"):
        return parse_client_field_key_config(
            json.dumps(self.keys),
            active,
        )

    def test_valid_configuration(self):
        config = self.config()

        self.assertEqual(
            config.active_key_id, "test-v1"
        )

        self.assertEqual(len(config.keyring), 2)

        for key in config.keyring.values():
            self.assertEqual(len(key), 32)

    def test_missing_configuration_rejected(self):
        for value in (None, "", " ", "{}"):
            with self.assertRaises(ClientFieldCryptoError):
                parse_client_field_key_config(
                    value, "test-v1"
                )

    def test_malformed_json_rejected(self):
        with self.assertRaises(ClientFieldCryptoError):
            parse_client_field_key_config(
                "{invalid", "test-v1"
            )

    def test_nonobject_configuration_rejected(self):
        for value in ("[]", "null", "123", '"text"'):
            with self.assertRaises(ClientFieldCryptoError):
                parse_client_field_key_config(
                    value, "test-v1"
                )

    def test_missing_active_key_rejected(self):
        with self.assertRaises(ClientFieldCryptoError):
            self.config("missing-key")

    def test_invalid_active_key_identifier(self):
        for value in (None, "", True, "invalid.key"):
            with self.assertRaises(ClientFieldCryptoError):
                self.config(value)

    def test_invalid_registered_key_identifier(self):
        self.keys["invalid.key"] = self.keys["test-v1"]

        with self.assertRaises(ClientFieldCryptoError):
            self.config()

    def test_invalid_key_material_rejected(self):
        self.keys["test-v1"] = "invalid"

        with self.assertRaises(ClientFieldCryptoError):
            self.config()

    def test_duplicate_identifier_rejected(self):
        encoded = json.dumps(self.keys["test-v1"])

        raw = (
            '{"test-v1":' + encoded
            + ',"test-v1":' + encoded + '}'
        )

        with self.assertRaises(ClientFieldCryptoError):
            parse_client_field_key_config(
                raw, "test-v1"
            )

    def test_duplicate_key_material_rejected(self):
        self.keys["test-v2"] = self.keys["test-v1"]

        with self.assertRaises(ClientFieldCryptoError):
            self.config()

    def test_keyring_immutable(self):
        config = self.config()

        with self.assertRaises(TypeError):
            config.keyring["another-key"] = b"invalid"

    def test_representation_redacted(self):
        config = self.config()

        for encoded in self.keys.values():
            self.assertTrue(
                encoded not in repr(config),
                "Encoded key representation must be redacted.",
            )

        for key in config.keyring.values():
            self.assertTrue(
                repr(key) not in repr(config),
                "Raw key representation must be redacted.",
            )

    def test_key_rotation_compatibility(self):
        old_config = self.config("test-v1")
        new_config = self.config("test-v2")

        context = {
            "spa_id": 101,
            "client_id": 202,
            "field_id": "client_health_profile.allergies",
        }

        old_value = encrypt_client_field(
            "Synthetic old value",
            keyring=old_config.keyring,
            key_id=old_config.active_key_id,
            **context,
        )

        new_value = encrypt_client_field(
            "Synthetic new value",
            keyring=new_config.keyring,
            key_id=new_config.active_key_id,
            **context,
        )

        self.assertEqual(
            decrypt_client_field(
                old_value,
                keyring=new_config.keyring,
                **context,
            ),
            "Synthetic old value",
        )

        self.assertEqual(
            decrypt_client_field(
                new_value,
                keyring=new_config.keyring,
                **context,
            ),
            "Synthetic new value",
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
