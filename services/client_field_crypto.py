"""Reusable authenticated encryption for PSP client fields.

Authorization must be established by the calling application.
This module does not access databases or runtime credentials.
"""

import base64
import binascii
import re
import secrets
from collections.abc import Mapping

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM


_VERSION = "pspcf1"

_KEY_ID_PATTERN = re.compile(
    r"[A-Za-z0-9_-]{1,32}"
)

_FIELD_PATTERN = re.compile(
    r"[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*"
)


class ClientFieldCryptoError(ValueError):
    """Client field encryption or authentication failed."""


def _encode(value):
    return base64.urlsafe_b64encode(value).decode("ascii")


def _decode(value):
    if not isinstance(value, str) or not value:
        raise ClientFieldCryptoError(
            "Invalid encoded encryption data."
        )

    try:
        decoded = base64.b64decode(
            value.encode("ascii"),
            altchars=b"-_",
            validate=True,
        )
    except (ValueError, binascii.Error):
        raise ClientFieldCryptoError(
            "Invalid encoded encryption data."
        ) from None

    if _encode(decoded) != value:
        raise ClientFieldCryptoError(
            "Noncanonical encryption data."
        )

    return decoded


def generate_encryption_key():
    """Generate a dedicated 256-bit key in memory."""
    return AESGCM.generate_key(bit_length=256)


def decode_encryption_key(encoded_key):
    """Decode and validate a Base64-encoded key."""
    key = _decode(encoded_key)

    if len(key) != 32:
        raise ClientFieldCryptoError(
            "Encryption key must contain 32 bytes."
        )

    return key


def _validate_key_id(key_id):
    if (
        not isinstance(key_id, str)
        or not _KEY_ID_PATTERN.fullmatch(key_id)
    ):
        raise ClientFieldCryptoError(
            "Invalid encryption key identifier."
        )


def _get_key(keyring, key_id):
    _validate_key_id(key_id)

    if not isinstance(keyring, Mapping):
        raise ClientFieldCryptoError(
            "Encryption key configuration unavailable."
        )

    key = keyring.get(key_id)

    if not isinstance(key, bytes) or len(key) != 32:
        raise ClientFieldCryptoError(
            "Required encryption key unavailable or invalid."
        )

    return key


def _validate_context(spa_id, client_id, field_id):
    for identifier in (spa_id, client_id):
        if type(identifier) is not int or identifier <= 0:
            raise ClientFieldCryptoError(
                "Valid client and business identifiers required."
            )

    if (
        not isinstance(field_id, str)
        or not _FIELD_PATTERN.fullmatch(field_id)
    ):
        raise ClientFieldCryptoError(
            "A valid permanent field identifier is required."
        )


def _associated_data(spa_id, client_id, field_id, key_id):
    _validate_context(spa_id, client_id, field_id)
    _validate_key_id(key_id)

    return (
        f"psp:client-field:{_VERSION}:"
        f"{key_id}:{spa_id}:{client_id}:{field_id}"
    ).encode("ascii")


def encrypt_client_field(
    value,
    *,
    spa_id,
    client_id,
    field_id,
    keyring,
    key_id,
):
    """Encrypt text before database storage.

    Preserve NULL. Encrypt empty strings as actual text.
    """

    aad = _associated_data(
        spa_id, client_id, field_id, key_id
    )

    key = _get_key(keyring, key_id)

    if value is None:
        return None

    if not isinstance(value, str):
        raise ClientFieldCryptoError(
            "Client field value must be text or NULL."
        )

    try:
        plaintext = value.encode("utf-8")
    except UnicodeError:
        raise ClientFieldCryptoError(
            "Client field encoding failed."
        ) from None

    nonce = secrets.token_bytes(12)

    ciphertext = AESGCM(key).encrypt(
        nonce,
        plaintext,
        aad,
    )

    return ".".join((
        _VERSION,
        key_id,
        _encode(nonce),
        _encode(ciphertext),
    ))


def decrypt_client_field(
    encrypted_value,
    *,
    spa_id,
    client_id,
    field_id,
    keyring,
):
    """Authenticate and decrypt a stored client field.

    Never interpret invalid ciphertext as plaintext.
    """

    _validate_context(spa_id, client_id, field_id)

    if encrypted_value is None:
        return None

    if not isinstance(encrypted_value, str):
        raise ClientFieldCryptoError(
            "Encrypted client field must be text."
        )

    parts = encrypted_value.split(".")

    if len(parts) != 4 or parts[0] != _VERSION:
        raise ClientFieldCryptoError(
            "Unsupported encrypted client field format."
        )

    _, key_id, nonce_encoded, ciphertext_encoded = parts

    key = _get_key(keyring, key_id)

    nonce = _decode(nonce_encoded)
    ciphertext = _decode(ciphertext_encoded)

    if len(nonce) != 12 or len(ciphertext) < 16:
        raise ClientFieldCryptoError(
            "Invalid encrypted client field data."
        )

    aad = _associated_data(
        spa_id, client_id, field_id, key_id
    )

    try:
        plaintext = AESGCM(key).decrypt(
            nonce,
            ciphertext,
            aad,
        )

        return plaintext.decode("utf-8")

    except (InvalidTag, UnicodeDecodeError):
        raise ClientFieldCryptoError(
            "Client field authentication failed."
        ) from None


def validate_encrypted_client_field(
    encrypted_value,
    *,
    spa_id,
    client_id,
    field_id,
    keyring,
):
    """Return True for an authenticated value or valid NULL.

    Raise an error if verification fails.
    """

    decrypt_client_field(
        encrypted_value,
        spa_id=spa_id,
        client_id=client_id,
        field_id=field_id,
        keyring=keyring,
    )

    return True
