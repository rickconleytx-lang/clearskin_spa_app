import secrets
import unittest
import uuid

from cryptography.fernet import Fernet

from services.psp_master_admin_apns_tokens import (
    APNsConfigurationError,
    APNsTokenError,
    APNsTokenVault,
    BUNDLE_IDENTIFIER,
    normalize_installation_id,
)


class APNsTokenVaultTests(unittest.TestCase):
    def setUp(self):
        self.vault = APNsTokenVault(
            Fernet.generate_key().decode("ascii"),
            secrets.token_hex(32),
        )
        self.installation = str(uuid.uuid4())
        self.token = "a1" * 32

    def protect(self, **changes):
        args = {
            "device_token": self.token,
            "installation_id": self.installation,
            "api_environment": "local",
            "apns_environment": "development",
        }
        args.update(changes)
        return self.vault.protect(**args)

    def reveal(self, record, **changes):
        args = {
            "device_token_ciphertext":
                record["device_token_ciphertext"],
            "device_token_hmac":
                record["device_token_hmac"],
            "installation_id": self.installation,
            "api_environment": "local",
            "apns_environment": "development",
        }
        args.update(changes)
        return self.vault.reveal(**args)

    def test_round_trip(self):
        record = self.protect()
        self.assertEqual(
            self.reveal(record),
            bytes.fromhex(self.token),
        )

    def test_plaintext_not_in_database_fields(self):
        record = self.protect()
        self.assertNotIn(
            self.token, record["device_token_ciphertext"]
        )
        self.assertNotIn(
            self.token, record["device_token_hmac"]
        )

    def test_duplicate_fingerprint_stable(self):
        first = self.protect()
        second = self.protect()
        self.assertEqual(
            first["device_token_hmac"],
            second["device_token_hmac"],
        )
        self.assertNotEqual(
            first["device_token_ciphertext"],
            second["device_token_ciphertext"],
        )

    def test_local_live_fingerprints_differ(self):
        local = self.protect()
        live = self.protect(api_environment="live")
        self.assertNotEqual(
            local["device_token_hmac"],
            live["device_token_hmac"],
        )

    def test_development_production_fingerprints_differ(self):
        development = self.protect()
        production = self.protect(
            apns_environment="production"
        )
        self.assertNotEqual(
            development["device_token_hmac"],
            production["device_token_hmac"],
        )

    def test_token_case_does_not_change_identity(self):
        lower = self.protect(device_token="ab" * 32)
        upper = self.protect(device_token="AB" * 32)
        self.assertEqual(
            lower["device_token_hmac"],
            upper["device_token_hmac"],
        )

    def test_installation_context_is_bound(self):
        record = self.protect()
        with self.assertRaises(APNsTokenError):
            self.reveal(
                record, installation_id=str(uuid.uuid4())
            )

    def test_environment_context_is_bound(self):
        record = self.protect()
        with self.assertRaises(APNsTokenError):
            self.reveal(record, api_environment="live")

    def test_tampered_ciphertext_rejected(self):
        record = self.protect()
        with self.assertRaises(APNsTokenError):
            self.reveal(
                record,
                device_token_ciphertext="invalid",
            )

    def test_wrong_fingerprint_rejected(self):
        record = self.protect()
        with self.assertRaises(APNsTokenError):
            self.reveal(
                record, device_token_hmac="0" * 64
            )

    def test_invalid_tokens_rejected(self):
        for value in ("", "xyz", "ABC", "aa bb", "gg"):
            with self.subTest(value=value):
                with self.assertRaises(APNsTokenError):
                    self.protect(device_token=value)

    def test_opaque_variable_length_token(self):
        for length in (16, 32, 64, 128):
            with self.subTest(length=length):
                token = "ab" * length
                record = self.protect(device_token=token)
                self.assertEqual(
                    self.reveal(record), bytes.fromhex(token)
                )

    def test_uuid_normalization(self):
        value = str(uuid.uuid4())
        self.assertEqual(
            normalize_installation_id(value.upper()),
            value,
        )

    def test_non_uuid4_rejected(self):
        with self.assertRaises(APNsTokenError):
            normalize_installation_id(str(uuid.uuid1()))

    def test_invalid_environments_rejected(self):
        with self.assertRaises(APNsTokenError):
            self.protect(api_environment="production")

        with self.assertRaises(APNsTokenError):
            self.protect(apns_environment="live")

    def test_invalid_encryption_key_rejected(self):
        with self.assertRaises(APNsConfigurationError):
            APNsTokenVault("invalid", secrets.token_hex(32))

    def test_invalid_fingerprint_key_rejected(self):
        with self.assertRaises(APNsConfigurationError):
            APNsTokenVault(
                Fernet.generate_key().decode("ascii"),
                "invalid",
            )

    def test_app_bundle_is_server_controlled(self):
        record = self.protect()
        self.assertEqual(
            record["bundle_identifier"],
            BUNDLE_IDENTIFIER,
        )


if __name__ == "__main__":
    unittest.main()
