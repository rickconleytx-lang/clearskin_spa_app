"""Explicit, environment-scoped APNs provider configuration.

Secrets are obtained from the worker's environment only.

No credential files, dotenv files or application configuration
are loaded automatically. No network connection is initiated.

Reuse one provider context for the lifetime of a worker.
"""

import os

from services.psp_master_admin_apns_tokens import (
    APNsTokenVault,
)

from services.psp_master_admin_apns_provider_auth import (
    APNsProviderAuthenticator,
)

from services.psp_master_admin_apns_transport import (
    APNsTransport,
    apns_transport_enabled,
)


class APNsProviderConfigurationError(ValueError):
    """Invalid or unavailable APNs provider configuration."""


SECRET_FIELDS = (
    "PSP_APNS_PROVIDER_TEAM_ID",
    "PSP_APNS_PROVIDER_KEY_ID",
    "PSP_APNS_PROVIDER_PRIVATE_KEY_PEM",
    "PSP_APNS_TOKEN_ENCRYPTION_KEY",
    "PSP_APNS_TOKEN_FINGERPRINT_KEY",
)


class APNsProviderContext:
    """Worker-owned configuration without credential representation."""

    def __init__(self, *, vault, transport):
        self.vault = vault
        self.transport = transport

    def __repr__(self):
        return "<APNsProviderContext>"

    def close(self):
        self.transport.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.close()

        return False


def load_apns_provider_context():
    """Return a configured provider context, or None when disabled.

    Validate all credentials before creating a delivery worker.
    Never generate replacement device-token encryption keys.

    Configuration errors contain no secret values.
    """

    if not apns_transport_enabled():
        return None

    try:
        values = {
            name: os.environ.get(name, "")
            for name in SECRET_FIELDS
        }

        if any(
            type(value) is not str or not value.strip()
            for value in values.values()
        ):
            raise ValueError()

        private_key = values[
            "PSP_APNS_PROVIDER_PRIVATE_KEY_PEM"
        ]

        if len(private_key) > 16384:
            raise ValueError()

        authenticator = APNsProviderAuthenticator(
            team_id=values["PSP_APNS_PROVIDER_TEAM_ID"],
            key_id=values["PSP_APNS_PROVIDER_KEY_ID"],
            private_key_pem=private_key.encode("ascii"),
        )

        vault = APNsTokenVault(
            values["PSP_APNS_TOKEN_ENCRYPTION_KEY"],
            values["PSP_APNS_TOKEN_FINGERPRINT_KEY"],
        )

        transport = APNsTransport(
            authenticator=authenticator,
        )

        return APNsProviderContext(
            vault=vault,
            transport=transport,
        )

    except Exception:
        raise APNsProviderConfigurationError(
            "APNs provider configuration unavailable"
        ) from None
