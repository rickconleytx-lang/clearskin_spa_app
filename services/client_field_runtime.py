"""Runtime configuration for protected client operations.

The application explicitly supplies its environment mapping.

Importing this module does not read environment variables,
generate encryption keys, connect to a database, or
activate encrypted storage.
"""

from collections.abc import Mapping

from .client_field_crypto import ClientFieldCryptoError

from .client_field_key_config import (
    KEYRING_ENV,
    ACTIVE_KEY_ID_ENV,
    parse_client_field_key_config,
)


def load_client_field_runtime_config(environ):
    """Return validated encryption configuration or fail closed."""

    if not isinstance(environ, Mapping):
        raise ClientFieldCryptoError(
            "Client encryption configuration unavailable."
        )

    try:
        return parse_client_field_key_config(
            environ.get(KEYRING_ENV),
            environ.get(ACTIVE_KEY_ID_ENV),
        )

    except ClientFieldCryptoError:
        raise ClientFieldCryptoError(
            "Client encryption configuration unavailable or invalid."
        ) from None
