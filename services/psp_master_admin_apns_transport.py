"""Protected Master Admin Apple APNs environment-scoped transport.

Only generic PSP notifications may be submitted.

The caller must hold the protected delivery authorization
transaction and possess a durably claimed delivery.

This module does not manage database transactions, load
credential files, retry deliveries or revoke registrations.
"""

import json
import logging
import os

from services.psp_master_admin_apns_environment import configured_apns_scope
import uuid

import httpx

from services.psp_master_admin_apns_payload import (
    build_apns_payload,
)

from services.psp_master_admin_apns_tokens import (
    BUNDLE_IDENTIFIER,
)


APNS_HOST = "https://api.sandbox.push.apple.com"
PRODUCTION_APNS_HOST = "https://api.push.apple.com"
MAX_RESPONSE_BYTES = 4096

TIMEOUTS = {
    "connect": 5.0,
    "read": 10.0,
    "write": 5.0,
    "pool": 5.0,
}

KNOWN_REASONS = {
    "BadCollapseId",
    "BadDeviceToken",
    "BadExpirationDate",
    "BadMessageId",
    "BadPriority",
    "BadTopic",
    "DeviceTokenNotForTopic",
    "DuplicateHeaders",
    "IdleTimeout",
    "InvalidPushType",
    "MissingDeviceToken",
    "MissingTopic",
    "PayloadEmpty",
    "TopicDisallowed",
    "BadCertificate",
    "BadCertificateEnvironment",
    "ExpiredProviderToken",
    "Forbidden",
    "InvalidProviderToken",
    "MissingProviderToken",
    "BadPath",
    "MethodNotAllowed",
    "Unregistered",
    "ExpiredToken",
    "PayloadTooLarge",
    "TooManyProviderTokenUpdates",
    "TooManyRequests",
    "InternalServerError",
    "ServiceUnavailable",
    "Shutdown",
}

REJECTION_STATUSES = {
    400, 403, 404, 405, 410, 413, 429
}


class APNsTransportError(ValueError):
    """Unavailable or invalid APNs transport configuration."""


def apns_transport_enabled():
    return (
        configured_apns_scope() is not None
        and os.environ.get("PSP_APNS_TRANSPORT_ENABLED", "").strip() == "1"
    )


def _validate_request(device_token, request_id):
    if (
        type(device_token) is not bytes
        or not 0 < len(device_token) <= 4096
    ):
        raise APNsTransportError(
            "Invalid APNs device token"
        )

    try:
        parsed = uuid.UUID(str(request_id))

        if parsed.version != 4:
            raise ValueError()

    except (ValueError, TypeError, AttributeError):
        raise APNsTransportError(
            "Invalid APNs request identifier"
        ) from None

    return str(parsed)


def _verify_safe_logging():
    # HTTP/2 debug logs can expose paths and headers.
    # Fail closed rather than transmitting while enabled.
    roots = ("httpx", "httpcore", "hpack", "h2")

    names = set(roots)

    names.update(
        name
        for name in logging.Logger.manager.loggerDict.copy()
        if any(
            name.startswith(root + ".")
            for root in roots
        )
    )

    if any(
        logging.getLogger(name).isEnabledFor(logging.DEBUG)
        for name in names
    ):
        raise APNsTransportError(
            "Unsafe HTTP transport logging configuration"
        )


def _response_reason(response):
    # Never persist or return arbitrary provider response text.
    if response.is_stream_consumed:
        raw = response.content

        if len(raw) > MAX_RESPONSE_BYTES:
            return None

    else:
        raw = bytearray()

        for chunk in response.iter_raw():
            if len(raw) + len(chunk) > MAX_RESPONSE_BYTES:
                return None

            raw.extend(chunk)

    try:
        payload = json.loads(raw)

        if not isinstance(payload, dict):
            return None

        reason = payload.get("reason")

        if (
            type(reason) is str
            and reason in KNOWN_REASONS
        ):
            return reason

    except (ValueError, UnicodeError, RecursionError):
        pass

    return None


def _classify_response(response, request_id):
    if response.http_version != "HTTP/2":
        return "uncertain", "UnexpectedHTTPVersion"

    if (
        response.headers.get("apns-id", "").lower()
        != request_id
    ):
        return "uncertain", "ResponseIdentityMismatch"

    status = response.status_code

    if status == 200:
        return "accepted", None

    if status in REJECTION_STATUSES:
        reason = _response_reason(response)

        # Device revocation requires a matching HTTP 410
        # response and a recognized inactive-token reason.
        if (
            reason in {"Unregistered", "ExpiredToken"}
            and status != 410
        ):
            reason = None

        return (
            "rejected",
            reason or f"HTTP{status}",
        )

    if status in (500, 503):
        return (
            "uncertain",
            _response_reason(response) or f"HTTP{status}",
        )

    # Unexpected statuses, including redirects, are never
    # followed or considered proof of delivery.
    return "uncertain", "UnexpectedProviderStatus"


class APNsTransport:

    def __init__(self, *, authenticator, transport=None):
        if not callable(
            getattr(authenticator, "provider_token", None)
        ):
            raise APNsTransportError(
                "Provider authenticator required"
            )

        self._scope = configured_apns_scope()
        self._authenticator = authenticator
        self._transport = transport
        self._closed = False

    def _get_transport(self):
        if self._transport is None:
            self._transport = httpx.HTTPTransport(
                http1=False,
                http2=True,
                verify=True,
                trust_env=False,
                retries=0,
            )

        return self._transport

    def submit(self, *, device_token, request_id):
        if self._closed:
            raise APNsTransportError(
                "APNs transport is closed"
            )

        if (
            not apns_transport_enabled()
            or self._scope is None
            or configured_apns_scope() != self._scope
        ):
            raise APNsTransportError(
                "APNs transport is disabled"
            )

        request_id = _validate_request(
            device_token, request_id
        )

        _verify_safe_logging()

        try:
            token = self._authenticator.provider_token()

            if (
                type(token) is not str
                or not token
                or len(token) > 4096
                or not token.isascii()
                or any(c.isspace() for c in token)
            ):
                raise ValueError()

            request = httpx.Request(
                "POST",
                (PRODUCTION_APNS_HOST
                 if self._scope == ("live", "production")
                 else APNS_HOST) + "/3/device/" + device_token.hex(),
                headers={
                    "authorization": "bearer " + token,
                    "apns-topic": BUNDLE_IDENTIFIER,
                    "apns-push-type": "alert",
                    "apns-priority": "10",
                    "apns-expiration": "0",
                    "apns-id": request_id,
                    "content-type": "application/json",
                },
                content=build_apns_payload(),
                extensions={
                    "timeout": TIMEOUTS.copy(),
                },
            )

        except Exception:
            raise APNsTransportError(
                "APNs request preparation failed"
            ) from None

        response = None

        try:
            # Direct transport avoids the normal HTTPX client
            # request URL logger and automatic redirect handling.
            #
            # Never print the request, URL, headers or exceptions.
            response = self._get_transport().handle_request(
                request
            )

            return _classify_response(
                response, request_id
            )

        except httpx.TimeoutException:
            return "uncertain", "ProviderTimeout"

        except Exception:
            return "uncertain", "ProviderTransportError"

        finally:
            if response is not None:
                try:
                    response.close()
                except Exception:
                    pass

    def close(self):
        self._closed = True

        if self._transport is not None:
            try:
                self._transport.close()
            except Exception:
                pass
