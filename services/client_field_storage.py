"""Protected storage adapter for designated client fields.

The caller must establish authorization and obtain the
storage state from the authoritative database record.

This service does not perform database operations,
read environment variables, or commit transactions.
"""

from collections.abc import Mapping

from .client_field_crypto import (
    ClientFieldCryptoError,
    encrypt_client_field,
    decrypt_client_field,
)

from .client_field_encryption_registry import (
    get_protected_client_fields,
)

from .client_field_key_config import (
    ClientFieldKeyConfig,
)


LEGACY_STORAGE_STATE = 0
ENCRYPTED_STORAGE_STATE = 1

_TABLE = "client_health_profile"


def get_protected_health_columns():
    """Derive protected health columns from the central registry."""

    prefix = _TABLE + "."

    return frozenset(
        field_id[len(prefix):]
        for field_id in get_protected_client_fields()
        if field_id.startswith(prefix)
    )


def _require_state(actual, expected):
    if type(actual) is not int or actual != expected:
        raise ClientFieldCryptoError(
            "Unexpected client field storage state."
        )


def _require_config(config):
    if not isinstance(config, ClientFieldKeyConfig):
        raise ClientFieldCryptoError(
            "Validated client field key configuration required."
        )


def _require_values(values):
    if not isinstance(values, Mapping):
        raise ClientFieldCryptoError(
            "Client field values must be a mapping."
        )

    if set(values) != get_protected_health_columns():
        raise ClientFieldCryptoError(
            "Protected client field collection is incomplete or invalid."
        )


def encrypt_health_fields(
    values,
    *,
    spa_id,
    client_id,
    config,
):
    """Prepare protected plaintext fields for encrypted storage.

    The returned values and storage state must be saved
    together in one authorized database transaction.
    """

    _require_config(config)
    _require_values(values)

    encrypted = {}

    for column in sorted(get_protected_health_columns()):
        encrypted[column] = encrypt_client_field(
            values[column],
            spa_id=spa_id,
            client_id=client_id,
            field_id=f"{_TABLE}.{column}",
            keyring=config.keyring,
            key_id=config.active_key_id,
        )

    return ENCRYPTED_STORAGE_STATE, encrypted


def decrypt_health_fields(
    values,
    *,
    storage_state,
    spa_id,
    client_id,
    config,
):
    """Read protected fields without a plaintext fallback."""

    _require_state(
        storage_state,
        ENCRYPTED_STORAGE_STATE,
    )

    _require_config(config)
    _require_values(values)

    decrypted = {}

    for column in sorted(get_protected_health_columns()):
        decrypted[column] = decrypt_client_field(
            values[column],
            spa_id=spa_id,
            client_id=client_id,
            field_id=f"{_TABLE}.{column}",
            keyring=config.keyring,
        )

    return decrypted


def migrate_legacy_health_fields(
    values,
    *,
    storage_state,
    spa_id,
    client_id,
    config,
):
    """Prepare an explicitly identified legacy record.

    Never automatically infer legacy state from a failed
    decryption or an unrecognized ciphertext format.
    """

    _require_state(
        storage_state,
        LEGACY_STORAGE_STATE,
    )

    _require_values(values)

    for value in values.values():
        if isinstance(value, str) and value.startswith("pspcf"):
            raise ClientFieldCryptoError(
                "Legacy field requires migration review."
            )

    return encrypt_health_fields(
        values,
        spa_id=spa_id,
        client_id=client_id,
        config=config,
    )
