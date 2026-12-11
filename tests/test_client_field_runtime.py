"""Runtime encryption configuration tests using synthetic keys."""

import base64
import json
import unittest

from services.client_field_crypto import (
    ClientFieldCryptoError,
    generate_encryption_key,
)

from services.client_field_key_config import (
    KEYRING_ENV,
    ACTIVE_KEY_ID_ENV,
)

from services.client_field_runtime import (
    load_client_field_runtime_config,
)


def synthetic_key():
    return base64.urlsafe_b64encode(
        generate_encryption_key()
    ).decode("ascii")


class ClientFieldRuntimeTests(unittest.TestCase):

    def setUp(self):
        self.encoded_key = synthetic_key()

        self.environ = {
            KEYRING_ENV: json.dumps({
                "test-v1": self.encoded_key,
            }),
            ACTIVE_KEY_ID_ENV: "test-v1",
        }

    def test_valid_runtime_configuration(self):
        config = load_client_field_runtime_config(
            self.environ
        )

        self.assertEqual(
            config.active_key_id,
            "test-v1",
        )

        self.assertEqual(
            config.keyring["test-v1"],
            base64.urlsafe_b64decode(self.encoded_key),
        )

    def test_missing_configuration_rejected(self):
        with self.assertRaises(ClientFieldCryptoError):
            load_client_field_runtime_config({})

    def test_missing_keyring_rejected(self):
        with self.assertRaises(ClientFieldCryptoError):
            load_client_field_runtime_config({
                ACTIVE_KEY_ID_ENV: "test-v1",
            })

    def test_missing_active_key_rejected(self):
        with self.assertRaises(ClientFieldCryptoError):
            load_client_field_runtime_config({
                KEYRING_ENV: self.environ[KEYRING_ENV],
            })

    def test_invalid_configuration_rejected(self):
        with self.assertRaises(ClientFieldCryptoError):
            load_client_field_runtime_config({
                KEYRING_ENV: "invalid-json",
                ACTIVE_KEY_ID_ENV: "test-v1",
            })

    def test_unrelated_settings_ignored(self):
        self.environ["UNRELATED_SYNTHETIC_SETTING"] = object()

        config = load_client_field_runtime_config(
            self.environ
        )

        self.assertEqual(
            set(config.keyring),
            {"test-v1"},
        )

    def test_environment_not_modified(self):
        original = dict(self.environ)

        load_client_field_runtime_config(
            self.environ
        )

        self.assertEqual(self.environ, original)

    def test_error_details_sanitized(self):
        marker = "SYNTHETIC_SECRET_MARKER"

        with self.assertRaises(
            ClientFieldCryptoError
        ) as result:
            load_client_field_runtime_config({
                KEYRING_ENV: marker,
                ACTIVE_KEY_ID_ENV: "test-v1",
            })

        self.assertNotIn(
            marker,
            str(result.exception),
        )

        self.assertEqual(
            str(result.exception),
            "Client encryption configuration unavailable or invalid.",
        )

    def test_rotated_runtime_configuration(self):
        self.environ[KEYRING_ENV] = json.dumps({
            "test-v1": self.encoded_key,
            "test-v2": synthetic_key(),
        })

        self.environ[ACTIVE_KEY_ID_ENV] = "test-v2"

        config = load_client_field_runtime_config(
            self.environ
        )

        self.assertEqual(
            config.active_key_id,
            "test-v2",
        )

        self.assertEqual(
            set(config.keyring),
            {"test-v1", "test-v2"},
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
