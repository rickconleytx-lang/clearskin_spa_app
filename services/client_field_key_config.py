"""Dedicated configuration for PSP client field encryption.

This module accepts explicit configuration values.
It does not read environment variables, generate persistent
keys, connect to databases, or perform application startup.
"""

import json
from dataclasses import dataclass, field
from types import MappingProxyType
from collections.abc import Mapping

from .client_field_crypto import (
    ClientFieldCryptoError,
    decode_encryption_key,
    _validate_key_id,
)


KEYRING_ENV = "PSP_CLIENT_FIELD_ENCRYPTION_KEYS"

ACTIVE_KEY_ID_ENV = (
    "PSP_CLIENT_FIELD_ENCRYPTION_ACTIVE_KEY_ID"
)


@dataclass(frozen=True)
class ClientFieldKeyConfig:
    """Validated key configuration with redacted representation."""

    active_key_id: str
    keyring: Mapping = field(repr=False)


def _reject_duplicate_keys(pairs):
    result = {}

    for key_id, value in pairs:
        if key_id in result:
            raise ClientFieldCryptoError(
                "Duplicate encryption key identifier."
            )

        result[key_id] = value

    return result


def parse_client_field_key_config(
    encoded_keyring,
    active_key_id,
):
    """Validate explicitly supplied client field encryption keys."""

    _validate_key_id(active_key_id)

    if (
        not isinstance(encoded_keyring, str)
        or not encoded_keyring.strip()
        or len(encoded_keyring) > 16384
    ):
        raise ClientFieldCryptoError(
            "Client field key configuration unavailable or invalid."
        )

    try:
        raw_keys = json.loads(
            encoded_keyring,
            object_pairs_hook=_reject_duplicate_keys,
        )
    except (ValueError, RecursionError):
        raise ClientFieldCryptoError(
            "Invalid client field key configuration."
        ) from None

    if not isinstance(raw_keys, dict) or not raw_keys:
        raise ClientFieldCryptoError(
            "Client field key configuration must be a nonempty object."
        )

    if len(raw_keys) > 32:
        raise ClientFieldCryptoError(
            "Client field key configuration exceeds supported size."
        )

    decoded_keys = {}

    for key_id, encoded_key in raw_keys.items():
        _validate_key_id(key_id)

        decoded_keys[key_id] = decode_encryption_key(
            encoded_key
        )

    if len(set(decoded_keys.values())) != len(decoded_keys):
        raise ClientFieldCryptoError(
            "Encryption key material must not be duplicated."
        )

    if active_key_id not in decoded_keys:
        raise ClientFieldCryptoError(
            "Active client field encryption key unavailable."
        )

    return ClientFieldKeyConfig(
        active_key_id=active_key_id,
        keyring=MappingProxyType(decoded_keys),
    )
