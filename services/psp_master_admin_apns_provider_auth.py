"""Apple APNs ES256 provider authentication.

Provider tokens are cached in memory only.

This module does not read credential files, contact Apple,
register devices, transmit notifications or modify databases.
"""

import math
import re

from threading import Lock
from time import time, monotonic

import jwt

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec


TOKEN_REFRESH_SECONDS = 45 * 60
MAX_CLOCK_DRIFT_SECONDS = 60


class APNsProviderAuthError(ValueError):
    """Invalid or unavailable APNs provider authentication."""


def _validate_identifier(value):
    if (
        type(value) is not str
        or not re.fullmatch(r"[A-Z0-9]{10}", value)
    ):
        raise APNsProviderAuthError(
            "Invalid Apple provider identifier"
        )

    return value


class APNsProviderAuthenticator:

    def __init__(self, *, team_id, key_id, private_key_pem):

        self._team_id = _validate_identifier(team_id)
        self._key_id = _validate_identifier(key_id)

        if (
            type(private_key_pem) is not bytes
            or not 0 < len(private_key_pem) <= 16384
        ):
            raise APNsProviderAuthError(
                "Invalid Apple provider signing key"
            )

        try:
            key = serialization.load_pem_private_key(
                private_key_pem,
                password=None,
            )

            if (
                not isinstance(
                    key, ec.EllipticCurvePrivateKey
                )
                or not isinstance(
                    key.curve, ec.SECP256R1
                )
            ):
                raise ValueError()

        except Exception:
            raise APNsProviderAuthError(
                "Invalid Apple provider signing key"
            ) from None

        self._key = key
        self._lock = Lock()

        self._token = None
        self._issued_at = None
        self._issued_monotonic = None

    def provider_token(self):
        """Return a cached or freshly signed APNs provider JWT."""

        with self._lock:

            wall_now = time()
            monotonic_now = monotonic()

            if (
                not math.isfinite(wall_now)
                or not math.isfinite(monotonic_now)
                or wall_now <= 0
            ):
                raise APNsProviderAuthError(
                    "Provider authentication clock unavailable"
                )

            now = int(wall_now)

            if self._token is not None:

                wall_age = now - self._issued_at

                elapsed = (
                    monotonic_now
                    - self._issued_monotonic
                )

                # Fail closed on significant clock changes.
                # Do not continually generate replacement tokens.
                if (
                    wall_age < 0
                    or elapsed < 0
                    or abs(wall_age - elapsed)
                        > MAX_CLOCK_DRIFT_SECONDS
                ):
                    raise APNsProviderAuthError(
                        "Provider authentication clock changed"
                    )

                if (
                    wall_age < TOKEN_REFRESH_SECONDS
                    and elapsed < TOKEN_REFRESH_SECONDS
                ):
                    return self._token

            try:
                token = jwt.encode(
                    {
                        "iss": self._team_id,
                        "iat": now,
                    },
                    self._key,
                    algorithm="ES256",
                    headers={
                        "kid": self._key_id,
                    },
                )

                if (
                    type(token) is not str
                    or not token
                ):
                    raise ValueError()

            except Exception:
                raise APNsProviderAuthError(
                    "Provider token signing failed"
                ) from None

            self._token = token
            self._issued_at = now
            self._issued_monotonic = monotonic_now

            return token
