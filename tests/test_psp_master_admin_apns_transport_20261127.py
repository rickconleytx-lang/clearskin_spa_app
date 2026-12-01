"""Offline tests for protected Apple APNs transport."""

import logging
import os
import unittest
import uuid

from unittest.mock import MagicMock, patch

import httpx

from services import (
    psp_master_admin_apns_transport as transport,
)

from services.psp_master_admin_apns_payload import (
    build_apns_payload,
)


ENVIRONMENT = {
    "PSP_APNS_API_ENVIRONMENT": "local",
    "PSP_APNS_ENVIRONMENT": "development",
    "PSP_APNS_TRANSPORT_ENABLED": "1",
}


class APNsTransportTests(unittest.TestCase):

    def setUp(self):
        environment = patch.dict(
            os.environ, ENVIRONMENT, clear=True
        )

        environment.start()
        self.addCleanup(environment.stop)

        self.auth = MagicMock()
        self.auth.provider_token.return_value = (
            "synthetic.provider.token"
        )

        self.request_id = str(uuid.uuid4())
        self.device_token = bytes(range(32))
        self.requests = []

        # Any accidental creation of a real HTTP transport
        # fails the test before a network request is possible.
        blocked = patch.object(
            transport.httpx,
            "HTTPTransport",
            side_effect=AssertionError(
                "Real HTTP transport prohibited"
            ),
        )

        blocked.start()
        self.addCleanup(blocked.stop)

    def make_sender(
        self,
        status=200,
        body=None,
        version=b"HTTP/2",
        response_id=None,
        failure=None,
    ):
        def handler(request):
            self.requests.append(request)

            if failure is not None:
                raise failure

            return httpx.Response(
                status,
                headers={
                    "apns-id": (
                        self.request_id
                        if response_id is None
                        else response_id
                    )
                },
                json=body,
                extensions={
                    "http_version": version,
                },
            )

        sender = transport.APNsTransport(
            authenticator=self.auth,
            transport=httpx.MockTransport(handler),
        )

        self.addCleanup(sender.close)

        return sender

    def submit(self, sender, **changes):
        values = {
            "device_token": self.device_token,
            "request_id": self.request_id,
        }

        values.update(changes)

        return sender.submit(**values)

    def test_disabled_and_nonlocal_configuration_blocks_submission(self):
        sender = self.make_sender()

        for values in (
            {"PSP_APNS_TRANSPORT_ENABLED": ""},
            {"PSP_APNS_TRANSPORT_ENABLED": "0"},
            {"PSP_APNS_API_ENVIRONMENT": "live"},
            {"PSP_APNS_ENVIRONMENT": "production"},
        ):
            with self.subTest(values=values):
                with patch.dict(os.environ, values):
                    with self.assertRaises(
                        transport.APNsTransportError
                    ):
                        self.submit(sender)

        self.assertEqual(self.requests, [])
        self.auth.provider_token.assert_not_called()

    def test_exact_sandbox_request_and_generic_payload(self):
        sender = self.make_sender()

        self.assertEqual(
            self.submit(sender),
            ("accepted", None),
        )

        self.assertEqual(len(self.requests), 1)

        request = self.requests[0]

        self.assertEqual(request.method, "POST")

        self.assertEqual(
            str(request.url),
            "https://api.sandbox.push.apple.com/3/device/"
            + self.device_token.hex(),
        )

        self.assertEqual(
            request.headers["authorization"],
            "bearer synthetic.provider.token",
        )

        self.assertEqual(
            request.headers["apns-topic"],
            "com.justpeachydata.PeachSuiteProMasterAdmin",
        )

        self.assertEqual(
            request.headers["apns-push-type"], "alert"
        )

        self.assertEqual(
            request.headers["apns-priority"], "10"
        )

        self.assertEqual(
            request.headers["apns-expiration"], "0"
        )

        self.assertEqual(
            request.headers["apns-id"], self.request_id
        )

        self.assertEqual(
            request.content,
            build_apns_payload(),
        )

        self.assertEqual(
            request.extensions["timeout"],
            transport.TIMEOUTS,
        )

    def test_invalid_device_token_and_request_identifier(self):
        sender = self.make_sender()

        for values in (
            {"device_token": b""},
            {"device_token": "not-bytes"},
            {"device_token": b"x" * 4097},
            {"request_id": "invalid"},
            {"request_id": str(uuid.uuid1())},
        ):
            with self.subTest(values=values):
                with self.assertRaises(
                    transport.APNsTransportError
                ):
                    self.submit(sender, **values)

        self.assertEqual(self.requests, [])
        self.auth.provider_token.assert_not_called()

    def test_known_apple_rejection(self):
        for status, reason in (
            (400, "BadDeviceToken"),
            (403, "ExpiredProviderToken"),
            (410, "Unregistered"),
            (429, "TooManyRequests"),
        ):
            sender = self.make_sender(
                status=status,
                body={"reason": reason},
            )

            self.assertEqual(
                self.submit(sender),
                ("rejected", reason),
            )

        self.assertEqual(len(self.requests), 4)

    def test_unknown_provider_reason_not_exposed(self):
        sender = self.make_sender(
            status=400,
            body={
                "reason": "synthetic-private-provider-response"
            },
        )

        self.assertEqual(
            self.submit(sender),
            ("rejected", "HTTP400"),
        )

    def test_oversized_provider_response_not_exposed(self):
        sender = self.make_sender(
            status=400,
            body={
                "reason": "x" * 10000,
            },
        )

        self.assertEqual(
            self.submit(sender),
            ("rejected", "HTTP400"),
        )

    def test_server_failures_are_uncertain(self):
        for status, reason in (
            (500, "InternalServerError"),
            (503, "Shutdown"),
        ):
            sender = self.make_sender(
                status=status,
                body={"reason": reason},
            )

            self.assertEqual(
                self.submit(sender),
                ("uncertain", reason),
            )

        self.assertEqual(len(self.requests), 2)

    def test_wrong_http_version_is_never_accepted(self):
        sender = self.make_sender(
            version=b"HTTP/1.1"
        )

        self.assertEqual(
            self.submit(sender),
            ("uncertain", "UnexpectedHTTPVersion"),
        )

    def test_wrong_or_missing_response_identity(self):
        for value in (
            str(uuid.uuid4()), ""
        ):
            sender = self.make_sender(
                response_id=value
            )

            self.assertEqual(
                self.submit(sender),
                (
                    "uncertain",
                    "ResponseIdentityMismatch",
                ),
            )

    def test_redirect_never_followed(self):
        sender = self.make_sender(status=307)

        self.assertEqual(
            self.submit(sender),
            (
                "uncertain",
                "UnexpectedProviderStatus",
            ),
        )

        self.assertEqual(len(self.requests), 1)

    def test_timeout_never_retries(self):
        sender = self.make_sender(
            failure=httpx.ReadTimeout(
                "synthetic-private-value"
            )
        )

        self.assertEqual(
            self.submit(sender),
            ("uncertain", "ProviderTimeout"),
        )

        self.assertEqual(len(self.requests), 1)

    def test_transport_error_never_retries(self):
        sender = self.make_sender(
            failure=httpx.ConnectError(
                "synthetic-private-value"
            )
        )

        self.assertEqual(
            self.submit(sender),
            (
                "uncertain",
                "ProviderTransportError",
            ),
        )

        self.assertEqual(len(self.requests), 1)

    def test_authentication_failure_is_sanitized(self):
        sender = self.make_sender()

        self.auth.provider_token.side_effect = (
            RuntimeError("synthetic-private-credential")
        )

        with self.assertRaises(
            transport.APNsTransportError
        ) as error:
            self.submit(sender)

        self.assertEqual(
            str(error.exception),
            "APNs request preparation failed",
        )

        self.assertEqual(self.requests, [])

    def test_debug_logging_blocks_submission(self):
        sender = self.make_sender()

        logger = logging.getLogger("hpack")

        original = logger.level
        logger.setLevel(logging.DEBUG)

        try:
            with self.assertRaises(
                transport.APNsTransportError
            ):
                self.submit(sender)

        finally:
            logger.setLevel(original)

        self.assertEqual(self.requests, [])
        self.auth.provider_token.assert_not_called()

    def test_closed_transport_blocks_submission(self):
        sender = self.make_sender()
        sender.close()

        with self.assertRaises(
            transport.APNsTransportError
        ):
            self.submit(sender)

        self.assertEqual(self.requests, [])


    def test_expired_device_token_is_recognized(self):
        sender = self.make_sender(
            status=410,
            body={"reason": "ExpiredToken"},
        )

        self.assertEqual(
            self.submit(sender),
            ("rejected", "ExpiredToken"),
        )

    def test_inactive_token_reason_requires_http_410(self):
        for status in (400, 403, 429):
            for reason in ("Unregistered", "ExpiredToken"):
                with self.subTest(status=status, reason=reason):

                    sender = self.make_sender(
                        status=status,
                        body={"reason": reason},
                    )

                    self.assertEqual(
                        self.submit(sender),
                        ("rejected", f"HTTP{status}"),
                    )


if __name__ == "__main__":
    unittest.main()
