"""Secure APNs token protection for the Master Admin iPhone app.

No database operations, network calls, logging, or credentials are
created by this module.
"""

import hmac
import json
import re
import uuid
from hashlib import sha256

from cryptography.fernet import Fernet, InvalidToken

BUNDLE_IDENTIFIER = "com.justpeachydata.PeachSuiteProMasterAdmin"


class APNsTokenError(ValueError):
    pass


class APNsConfigurationError(ValueError):
    pass


def normalize_installation_id(value):
    if not isinstance(value, str):
        raise APNsTokenError("Invalid device installation identifier.")

    try:
        parsed = uuid.UUID(value)
    except (ValueError, AttributeError, TypeError):
        raise APNsTokenError(
            "Invalid device installation identifier."
        ) from None

    if parsed.version != 4:
        raise APNsTokenError(
            "A random version-4 installation identifier is required."
        )

    return str(parsed)


def validate_environment(value, allowed):
    if not isinstance(value, str) or value not in allowed:
        raise APNsTokenError("Invalid APNs registration environment.")
    return value


def token_bytes(value):
    # APNs tokens are opaque. Do not assume a fixed 32-byte length.
    if (
        not isinstance(value, str)
        or not value
        or len(value) > 8192
        or len(value) % 2 != 0
        or not re.fullmatch(r"[0-9a-fA-F]+", value)
    ):
        raise APNsTokenError("Invalid APNs device token.")

    return bytes.fromhex(value)


class APNsTokenVault:
    """Encrypt APNs tokens and generate keyed duplicate fingerprints."""

    def __init__(self, encryption_key, fingerprint_key_hex):
        try:
            if not isinstance(encryption_key, str):
                raise ValueError()
            self._cipher = Fernet(encryption_key.encode("ascii"))
        except (ValueError, TypeError, UnicodeError):
            raise APNsConfigurationError(
                "Invalid APNs encryption key configuration."
            ) from None

        if (
            not isinstance(fingerprint_key_hex, str)
            or not re.fullmatch(
                r"[0-9a-fA-F]{64}", fingerprint_key_hex
            )
        ):
            raise APNsConfigurationError(
                "Invalid APNs fingerprint key configuration."
            )

        self._fingerprint_key = bytes.fromhex(
            fingerprint_key_hex
        )

    def _fingerprint(
        self, raw_token, api_environment, apns_environment
    ):
        message = (
            b"PSP-MASTER-ADMIN-APNS-V1\x00"
            + api_environment.encode("ascii")
            + b"\x00"
            + apns_environment.encode("ascii")
            + b"\x00"
            + BUNDLE_IDENTIFIER.encode("ascii")
            + b"\x00"
            + raw_token
        )

        return hmac.new(
            self._fingerprint_key,
            message,
            sha256,
        ).hexdigest()

    def protect(
        self,
        *,
        device_token,
        installation_id,
        api_environment,
        apns_environment,
    ):
        installation = normalize_installation_id(
            installation_id
        )
        api_environment = validate_environment(
            api_environment, {"local", "live"}
        )
        apns_environment = validate_environment(
            apns_environment, {"development", "production"}
        )

        raw = token_bytes(device_token)

        payload = {
            "token": raw.hex(),
            "installation_id": installation,
            "api_environment": api_environment,
            "apns_environment": apns_environment,
            "bundle_identifier": BUNDLE_IDENTIFIER,
        }

        encrypted = self._cipher.encrypt(
            json.dumps(
                payload,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).decode("ascii")

        return {
            "installation_id": installation,
            "api_environment": api_environment,
            "apns_environment": apns_environment,
            "bundle_identifier": BUNDLE_IDENTIFIER,
            "device_token_hmac": self._fingerprint(
                raw, api_environment, apns_environment
            ),
            "device_token_ciphertext": encrypted,
        }

    def reveal(
        self,
        *,
        device_token_ciphertext,
        device_token_hmac,
        installation_id,
        api_environment,
        apns_environment,
    ):
        installation = normalize_installation_id(
            installation_id
        )
        api_environment = validate_environment(
            api_environment, {"local", "live"}
        )
        apns_environment = validate_environment(
            apns_environment, {"development", "production"}
        )

        try:
            plaintext = self._cipher.decrypt(
                device_token_ciphertext.encode("ascii")
            )

            payload = json.loads(
                plaintext.decode("utf-8")
            )

            if (
                payload["installation_id"] != installation
                or payload["api_environment"] != api_environment
                or payload["apns_environment"] != apns_environment
                or payload["bundle_identifier"] != BUNDLE_IDENTIFIER
            ):
                raise APNsTokenError(
                    "APNs registration context mismatch."
                )

            raw = token_bytes(payload["token"])

            calculated = self._fingerprint(
                raw, api_environment, apns_environment
            )

            if not hmac.compare_digest(
                calculated, device_token_hmac
            ):
                raise APNsTokenError(
                    "APNs token integrity verification failed."
                )

            return raw

        except (
            InvalidToken, ValueError, TypeError,
            KeyError, UnicodeError, AttributeError
        ):
            raise APNsTokenError(
                "APNs registration cannot be decrypted or verified."
            ) from None
