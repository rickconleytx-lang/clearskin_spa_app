"""Offline Apple provider authentication regression tests."""

import unittest

from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import jwt

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa

from services import (
    psp_master_admin_apns_provider_auth as auth,
)


TEAM = "TEAM123456"
KEY = "KEY1234567"

START = 1800000000
MONOTONIC_START = 10000


def private_pem(key):
    return key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )


class APNsProviderAuthTests(unittest.TestCase):

    def setUp(self):
        self.key = ec.generate_private_key(
            ec.SECP256R1()
        )

        self.pem = private_pem(self.key)

        self.authenticator = auth.APNsProviderAuthenticator(
            team_id=TEAM,
            key_id=KEY,
            private_key_pem=self.pem,
        )

        wall = patch.object(
            auth,
            "time",
            return_value=START,
        )

        monotonic = patch.object(
            auth,
            "monotonic",
            return_value=MONOTONIC_START,
        )

        self.wall = wall.start()
        self.monotonic = monotonic.start()

        self.addCleanup(wall.stop)
        self.addCleanup(monotonic.stop)

    def advance(self, seconds):
        self.wall.return_value = START + seconds

        self.monotonic.return_value = (
            MONOTONIC_START + seconds
        )

    def decode(self, token):
        return jwt.decode(
            token,
            self.key.public_key(),
            algorithms=["ES256"],
            issuer=TEAM,
            options={
                "verify_iat": False,
                "require": ["iss", "iat"],
            },
        )

    def test_actual_es256_signature_and_claims(self):
        token = self.authenticator.provider_token()

        header = jwt.get_unverified_header(token)

        self.assertEqual(header["alg"], "ES256")
        self.assertEqual(header["kid"], KEY)

        self.assertEqual(
            self.decode(token),
            {
                "iss": TEAM,
                "iat": START,
            },
        )

        unrelated_key = ec.generate_private_key(
            ec.SECP256R1()
        )

        with self.assertRaises(
            jwt.InvalidSignatureError
        ):
            jwt.decode(
                token,
                unrelated_key.public_key(),
                algorithms=["ES256"],
                options={"verify_iat": False},
            )

    def test_cached_token_reused_before_refresh(self):
        initial = self.authenticator.provider_token()

        self.advance(2699)

        self.assertEqual(
            self.authenticator.provider_token(),
            initial,
        )

    def test_token_refreshed_at_45_minutes(self):
        initial = self.authenticator.provider_token()

        self.advance(2700)

        refreshed = self.authenticator.provider_token()

        self.assertNotEqual(initial, refreshed)

        self.assertEqual(
            self.decode(refreshed)["iat"],
            START + 2700,
        )

        self.assertEqual(
            self.authenticator.provider_token(),
            refreshed,
        )

    def test_invalid_apple_identifiers_rejected(self):
        for value in (
            None,
            "",
            "short",
            "lowercase1",
            " TEAM123456",
            "TEAM12345!",
        ):
            for field in ("team_id", "key_id"):
                with self.subTest(field=field, value=value):

                    values = {
                        "team_id": TEAM,
                        "key_id": KEY,
                        "private_key_pem": self.pem,
                    }

                    values[field] = value

                    with self.assertRaises(
                        auth.APNsProviderAuthError
                    ):
                        auth.APNsProviderAuthenticator(
                            **values
                        )

    def test_wrong_curve_and_invalid_keys_rejected(self):
        for pem in (
            b"",
            b"invalid-pem",
            private_pem(
                ec.generate_private_key(
                    ec.SECP384R1()
                )
            ),
            private_pem(
                rsa.generate_private_key(
                    public_exponent=65537,
                    key_size=2048,
                )
            ),
        ):
            with self.assertRaisesRegex(
                auth.APNsProviderAuthError,
                "Invalid Apple provider signing key",
            ):
                auth.APNsProviderAuthenticator(
                    team_id=TEAM,
                    key_id=KEY,
                    private_key_pem=pem,
                )

    def test_clock_rollback_and_drift_fail_closed(self):
        self.authenticator.provider_token()

        self.advance(-1)

        with self.assertRaises(
            auth.APNsProviderAuthError
        ):
            self.authenticator.provider_token()

        self.advance(10)

        self.wall.return_value = START + 500

        with self.assertRaises(
            auth.APNsProviderAuthError
        ):
            self.authenticator.provider_token()

    def test_signing_failure_does_not_expose_credentials(self):
        with patch.object(
            auth.jwt,
            "encode",
            side_effect=RuntimeError(
                "synthetic-sensitive-value"
            ),
        ):
            with self.assertRaises(
                auth.APNsProviderAuthError
            ) as error:
                self.authenticator.provider_token()

            self.assertEqual(
                str(error.exception),
                "Provider token signing failed",
            )

            self.assertIsNone(
                self.authenticator._token
            )

    def test_concurrent_requests_share_one_cached_token(self):
        with patch.object(
            auth.jwt,
            "encode",
            wraps=auth.jwt.encode,
        ) as sign:

            with ThreadPoolExecutor(
                max_workers=8
            ) as executor:

                tokens = list(
                    executor.map(
                        lambda _: (
                            self.authenticator.provider_token()
                        ),
                        range(24),
                    )
                )

            self.assertEqual(len(set(tokens)), 1)
            self.assertEqual(sign.call_count, 1)

            self.decode(tokens[0])


if __name__ == "__main__":
    unittest.main()
