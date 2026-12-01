"""Offline tests for secure APNs provider configuration."""

import os
import secrets
import unittest
import uuid

from unittest.mock import MagicMock, patch

import jwt

from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from services import (
    psp_master_admin_apns_provider_config as config,
)

from services import (
    psp_master_admin_apns_transport as transport,
)


class APNsProviderConfigurationTests(unittest.TestCase):

    def setUp(self):
        self.key = ec.generate_private_key(
            ec.SECP256R1()
        )

        self.pem = self.key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        ).decode("ascii")

        self.values = {
            "PSP_APNS_API_ENVIRONMENT": "local",
            "PSP_APNS_ENVIRONMENT": "development",
            "PSP_APNS_TRANSPORT_ENABLED": "1",
            "PSP_APNS_PROVIDER_TEAM_ID": "TEAM123456",
            "PSP_APNS_PROVIDER_KEY_ID": "KEY1234567",
            "PSP_APNS_PROVIDER_PRIVATE_KEY_PEM": self.pem,
            "PSP_APNS_TOKEN_ENCRYPTION_KEY":
                Fernet.generate_key().decode("ascii"),
            "PSP_APNS_TOKEN_FINGERPRINT_KEY":
                secrets.token_hex(32),
        }

        environment = patch.dict(
            os.environ,
            self.values,
            clear=True,
        )

        environment.start()
        self.addCleanup(environment.stop)

        blocked = patch.object(
            transport.httpx,
            "HTTPTransport",
            side_effect=AssertionError(
                "Actual HTTP transport prohibited"
            ),
        )

        self.blocked_transport = blocked.start()
        self.addCleanup(blocked.stop)

    def load(self):
        return config.load_apns_provider_context()

    def test_disabled_configuration_does_not_read_secrets(self):
        os.environ["PSP_APNS_TRANSPORT_ENABLED"] = "0"

        with patch.object(
            config.os.environ,
            "get",
            wraps=config.os.environ.get,
        ) as read:

            self.assertIsNone(self.load())

            fields = {
                call.args[0]
                for call in read.call_args_list
            }

            self.assertFalse(
                fields.intersection(config.SECRET_FIELDS)
            )

    def test_nonlocal_and_production_configuration_blocked(self):
        for values in (
            {"PSP_APNS_API_ENVIRONMENT": "live"},
            {"PSP_APNS_ENVIRONMENT": "production"},
            {"PSP_APNS_TRANSPORT_ENABLED": ""},
        ):
            with self.subTest(values=values):
                with patch.dict(os.environ, values):
                    self.assertIsNone(self.load())

        self.blocked_transport.assert_not_called()

    def test_each_missing_credential_fails_closed(self):
        for field in config.SECRET_FIELDS:
            with self.subTest(field=field):
                with patch.dict(
                    os.environ,
                    {field: ""},
                ):
                    with self.assertRaisesRegex(
                        config.APNsProviderConfigurationError,
                        "^APNs provider configuration unavailable$",
                    ):
                        self.load()

        self.blocked_transport.assert_not_called()

    def test_invalid_credentials_fail_closed(self):
        for field, value in (
            ("PSP_APNS_PROVIDER_TEAM_ID", "invalid"),
            ("PSP_APNS_PROVIDER_KEY_ID", "invalid"),
            (
                "PSP_APNS_PROVIDER_PRIVATE_KEY_PEM",
                "invalid-private-key",
            ),
            (
                "PSP_APNS_PROVIDER_PRIVATE_KEY_PEM",
                "x" * 16385,
            ),
            (
                "PSP_APNS_TOKEN_ENCRYPTION_KEY",
                "invalid-encryption-key",
            ),
            (
                "PSP_APNS_TOKEN_FINGERPRINT_KEY",
                "invalid-fingerprint-key",
            ),
        ):
            with self.subTest(field=field):
                with patch.dict(
                    os.environ,
                    {field: value},
                ):
                    with self.assertRaisesRegex(
                        config.APNsProviderConfigurationError,
                        "^APNs provider configuration unavailable$",
                    ):
                        self.load()

    def test_valid_context_uses_actual_configured_signing_key(self):
        with self.load() as context:

            self.assertIsInstance(
                context,
                config.APNsProviderContext,
            )

            token = (
                context.transport
                ._authenticator.provider_token()
            )

            claims = jwt.decode(
                token,
                self.key.public_key(),
                algorithms=["ES256"],
                issuer="TEAM123456",
            )

            self.assertEqual(
                claims["iss"],
                "TEAM123456",
            )

            self.assertEqual(
                jwt.get_unverified_header(token)["kid"],
                "KEY1234567",
            )

        self.blocked_transport.assert_not_called()

    def test_existing_device_token_keys_reused(self):
        original = config.APNsTokenVault(
            self.values["PSP_APNS_TOKEN_ENCRYPTION_KEY"],
            self.values["PSP_APNS_TOKEN_FINGERPRINT_KEY"],
        )

        raw = bytes(range(32))

        protected = original.protect(
            device_token=raw.hex(),
            installation_id=str(uuid.uuid4()),
            api_environment="local",
            apns_environment="development",
        )

        with self.load() as context:
            recovered = context.vault.reveal(
                device_token_ciphertext=(
                    protected["device_token_ciphertext"]
                ),
                device_token_hmac=(
                    protected["device_token_hmac"]
                ),
                installation_id=protected["installation_id"],
                api_environment="local",
                apns_environment="development",
            )

        self.assertEqual(recovered, raw)

    def test_context_representation_contains_no_secrets(self):
        with self.load() as context:

            self.assertEqual(
                repr(context),
                "<APNsProviderContext>",
            )

            for field in config.SECRET_FIELDS:
                self.assertNotIn(
                    self.values[field],
                    repr(context),
                )

    def test_context_closes_transport_on_exception(self):
        sender = MagicMock()

        context = config.APNsProviderContext(
            vault=MagicMock(),
            transport=sender,
        )

        with self.assertRaisesRegex(
            RuntimeError,
            "synthetic-worker-error",
        ):
            with context:
                raise RuntimeError(
                    "synthetic-worker-error"
                )

        sender.close.assert_called_once()

    def test_load_does_not_create_http_connection(self):
        context = self.load()

        self.addCleanup(context.close)

        self.assertIsNone(
            context.transport._transport
        )

        self.blocked_transport.assert_not_called()


if __name__ == "__main__":
    unittest.main()
