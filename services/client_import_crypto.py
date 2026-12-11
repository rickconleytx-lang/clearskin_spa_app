"""Authenticated encryption for persistent Client import payloads.

Authorization and authoritative database storage state
must be established by the calling application.

No database connections, environment reads, or
transaction commits are performed by this module.
"""

import json

from .client_field_crypto import (
    ClientFieldCryptoError,
    encrypt_client_field,
    decrypt_client_field,
)

from .client_field_key_config import (
    ClientFieldKeyConfig,
)


LEGACY_IMPORT_STATE = 0
ENCRYPTED_IMPORT_STATE = 1

_ENVELOPE_KEY = "psp_encrypted_payload"

_ALLOWED_COLUMNS = frozenset({
    "source_data",
    "mapped_data",
})


def _require_state(actual, expected):
    if type(actual) is not int or actual != expected:
        raise ClientFieldCryptoError(
            "Unexpected client import storage state."
        )


def _require_config(config):
    if not isinstance(config, ClientFieldKeyConfig):
        raise ClientFieldCryptoError(
            "Validated encryption configuration required."
        )


def _context(
    *,
    spa_id,
    business_unit_id,
    import_run_id,
    source_row_number,
    column,
):
    for identifier in (
        spa_id,
        business_unit_id,
        import_run_id,
        source_row_number,
    ):
        if type(identifier) is not int or identifier <= 0:
            raise ClientFieldCryptoError(
                "Invalid client import identity."
            )

    if source_row_number < 2:
        raise ClientFieldCryptoError(
            "Invalid import source row number."
        )

    if (
        not isinstance(column, str)
        or column not in _ALLOWED_COLUMNS
    ):
        raise ClientFieldCryptoError(
            "Unsupported client import payload type."
        )

    return {
        "spa_id": spa_id,
        "business_unit_id": business_unit_id,
        "import_run_id": import_run_id,
        "source_row_number": source_row_number,
        "column": column,
    }


def _require_payload(payload):
    if not isinstance(payload, dict):
        raise ClientFieldCryptoError(
            "Client import payload must be a JSON object."
        )

    if _ENVELOPE_KEY in payload:
        raise ClientFieldCryptoError(
            "Import payload requires encryption state review."
        )


def encrypt_import_payload(
    payload,
    *,
    spa_id,
    business_unit_id,
    import_run_id,
    source_row_number,
    column,
    config,
):
    """Return an encrypted JSON-compatible storage envelope."""

    _require_config(config)
    _require_payload(payload)

    context = _context(
        spa_id=spa_id,
        business_unit_id=business_unit_id,
        import_run_id=import_run_id,
        source_row_number=source_row_number,
        column=column,
    )

    document = {
        "context": context,
        "payload": payload,
    }

    try:
        serialized = json.dumps(
            document,
            ensure_ascii=True,
            allow_nan=False,
            separators=(",", ":"),
        )

        if json.loads(serialized) != document:
            raise ValueError("Invalid JSON representation.")

    except (TypeError, ValueError, RecursionError):
        raise ClientFieldCryptoError(
            "Client import payload serialization failed."
        ) from None

    # Reuse the existing authenticated encryption primitive.
    # The generic record identity slot receives the import run
    # ID, not a client ID. The import field namespace separates
    # this ciphertext from actual client health profile values.
    # Workspace and source row identity are authenticated
    # within the encrypted document and checked on every read.

    encrypted = encrypt_client_field(
        serialized,
        spa_id=spa_id,
        client_id=import_run_id,
        field_id=f"import_run_rows.{column}",
        keyring=config.keyring,
        key_id=config.active_key_id,
    )

    return ENCRYPTED_IMPORT_STATE, {
        _ENVELOPE_KEY: encrypted,
    }


def decrypt_import_payload(
    stored_payload,
    *,
    storage_state,
    spa_id,
    business_unit_id,
    import_run_id,
    source_row_number,
    column,
    config,
):
    """Authenticate and recover one authorized import payload."""

    _require_state(
        storage_state,
        ENCRYPTED_IMPORT_STATE,
    )

    _require_config(config)

    context = _context(
        spa_id=spa_id,
        business_unit_id=business_unit_id,
        import_run_id=import_run_id,
        source_row_number=source_row_number,
        column=column,
    )

    if (
        not isinstance(stored_payload, dict)
        or set(stored_payload) != {_ENVELOPE_KEY}
        or not isinstance(
            stored_payload[_ENVELOPE_KEY], str
        )
    ):
        raise ClientFieldCryptoError(
            "Invalid encrypted import payload."
        )

    serialized = decrypt_client_field(
        stored_payload[_ENVELOPE_KEY],
        spa_id=spa_id,
        client_id=import_run_id,
        field_id=f"import_run_rows.{column}",
        keyring=config.keyring,
    )

    try:
        document = json.loads(serialized)

    except (ValueError, TypeError, RecursionError):
        raise ClientFieldCryptoError(
            "Invalid authenticated import document."
        ) from None

    if (
        not isinstance(document, dict)
        or set(document) != {"context", "payload"}
        or document["context"] != context
        or not isinstance(document["payload"], dict)
    ):
        raise ClientFieldCryptoError(
            "Client import payload context mismatch."
        )

    _require_payload(document["payload"])

    return document["payload"]


def migrate_legacy_import_payload(
    payload,
    *,
    storage_state,
    spa_id,
    business_unit_id,
    import_run_id,
    source_row_number,
    column,
    config,
):
    """Prepare an explicitly identified legacy import payload."""

    _require_state(
        storage_state,
        LEGACY_IMPORT_STATE,
    )

    return encrypt_import_payload(
        payload,
        spa_id=spa_id,
        business_unit_id=business_unit_id,
        import_run_id=import_run_id,
        source_row_number=source_row_number,
        column=column,
        config=config,
    )
