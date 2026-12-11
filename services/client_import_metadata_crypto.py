"""Authenticated encryption for Client import metadata."""

import json

from services.client_field_crypto import (
    ClientFieldCryptoError,
    encrypt_client_field,
    decrypt_client_field,
)

from services.client_field_key_config import (
    ClientFieldKeyConfig,
)


METADATA_STORAGE_STATE = 1

_ENVELOPE_KEY = "psp_encrypted_metadata"

_RUN_FIELDS = frozenset({
    "source_filename",
    "mapping_json",
    "options_json",
})

_ROW_FIELDS = frozenset({
    "validation_errors",
    "duplicate_details",
    "error_message",
})


def _metadata_context(
    spa_id,
    business_unit_id,
    import_run_id,
    source_row_number,
):

    for value in (
        spa_id,
        business_unit_id,
        import_run_id,
    ):

        if type(value) is not int or value <= 0:

            raise ClientFieldCryptoError(
                "Invalid import metadata context."
            )

    if source_row_number is None:

        field_id = "import_runs.client_metadata"

    else:

        if (
            type(source_row_number) is not int
            or source_row_number < 2
        ):

            raise ClientFieldCryptoError(
                "Invalid import metadata context."
            )

        field_id = "import_run_rows.review_metadata"

    return {
        "spa_id": spa_id,
        "business_unit_id": business_unit_id,
        "import_run_id": import_run_id,
        "source_row_number": source_row_number,
        "field_id": field_id,
    }


def _require_config(config):

    if not isinstance(config, ClientFieldKeyConfig):

        raise ClientFieldCryptoError(
            "Import metadata encryption unavailable."
        )


def _require_metadata(payload, source_row_number):

    if not isinstance(payload, dict):

        raise ClientFieldCryptoError(
            "Invalid import metadata structure."
        )

    if source_row_number is None:

        valid = (
            set(payload) == _RUN_FIELDS
            and isinstance(payload["source_filename"], str)
            and isinstance(payload["mapping_json"], dict)
            and isinstance(payload["options_json"], dict)
        )

    else:

        valid = (
            set(payload) == _ROW_FIELDS
            and isinstance(payload["validation_errors"], list)
            and isinstance(payload["duplicate_details"], dict)
            and (
                payload["error_message"] is None
                or isinstance(payload["error_message"], str)
            )
        )

    if not valid:

        raise ClientFieldCryptoError(
            "Invalid import metadata structure."
        )


def encrypt_import_metadata(
    payload,
    *,
    spa_id,
    business_unit_id,
    import_run_id,
    source_row_number=None,
    config,
):
    """Encrypt run metadata or row review metadata."""

    _require_config(config)

    context = _metadata_context(
        spa_id,
        business_unit_id,
        import_run_id,
        source_row_number,
    )

    _require_metadata(payload, source_row_number)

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

            raise ValueError(
                "Noncanonical metadata document."
            )

    except (TypeError, ValueError, RecursionError):

        raise ClientFieldCryptoError(
            "Import metadata cannot be serialized."
        ) from None

    ciphertext = encrypt_client_field(
        serialized,
        spa_id=spa_id,
        client_id=import_run_id,
        field_id=context["field_id"],
        keyring=config.keyring,
        key_id=config.active_key_id,
    )

    return METADATA_STORAGE_STATE, {
        _ENVELOPE_KEY: ciphertext,
    }


def decrypt_import_metadata(
    stored_payload,
    *,
    storage_state,
    spa_id,
    business_unit_id,
    import_run_id,
    source_row_number=None,
    config,
):
    """Authenticate metadata without plaintext fallback."""

    if (
        type(storage_state) is not int
        or storage_state != METADATA_STORAGE_STATE
    ):

        raise ClientFieldCryptoError(
            "Invalid import metadata storage state."
        )

    _require_config(config)

    context = _metadata_context(
        spa_id,
        business_unit_id,
        import_run_id,
        source_row_number,
    )

    if (
        not isinstance(stored_payload, dict)
        or set(stored_payload) != {_ENVELOPE_KEY}
        or not isinstance(
            stored_payload[_ENVELOPE_KEY], str
        )
    ):

        raise ClientFieldCryptoError(
            "Invalid encrypted import metadata."
        )

    serialized = decrypt_client_field(
        stored_payload[_ENVELOPE_KEY],
        spa_id=spa_id,
        client_id=import_run_id,
        field_id=context["field_id"],
        keyring=config.keyring,
    )

    try:

        document = json.loads(serialized)

    except (ValueError, TypeError, RecursionError):

        raise ClientFieldCryptoError(
            "Invalid authenticated import metadata."
        ) from None

    if (
        not isinstance(document, dict)
        or set(document) != {"context", "payload"}
        or document["context"] != context
    ):

        raise ClientFieldCryptoError(
            "Import metadata context mismatch."
        )

    payload = document["payload"]

    _require_metadata(payload, source_row_number)

    return payload
