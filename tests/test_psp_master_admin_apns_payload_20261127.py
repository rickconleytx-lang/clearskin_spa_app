"""Offline privacy regression tests for APNs payloads."""

import json
import unittest

from services.psp_master_admin_apns_payload import (
    build_apns_payload,
)


class APNsPayloadTests(unittest.TestCase):

    def test_payload_is_valid_utf8_json(self):
        payload = build_apns_payload()

        self.assertIsInstance(payload, bytes)
        self.assertIsInstance(
            json.loads(payload.decode("utf-8")),
            dict,
        )

    def test_exact_approved_payload_fields(self):
        self.assertEqual(
            json.loads(build_apns_payload()),
            {
                "aps": {
                    "alert": {
                        "title": "Peach Suite Pro Alert",
                        "body": (
                            "A new Master Admin notification is available. "
                            "Open the app to view details."
                        ),
                    },
                    "sound": "default",
                },
                "psp_notification": "master_admin_alert",
            },
        )

    def test_payload_size_within_apns_limit(self):
        payload = build_apns_payload()

        self.assertGreater(len(payload), 0)
        self.assertLessEqual(len(payload), 4096)

    def test_cannot_pass_sensitive_alert_or_account_data(self):
        for field in (
            "alert_title",
            "alert_message",
            "user_id",
            "spa_id",
            "notification_id",
            "device_token",
            "access_token",
        ):
            with self.subTest(field=field):
                with self.assertRaises(TypeError):
                    build_apns_payload(
                        **{field: "synthetic-private-data"}
                    )

    def test_decoded_payload_changes_cannot_affect_future_payloads(self):
        original = build_apns_payload()

        decoded = json.loads(original)
        decoded["aps"]["alert"]["body"] = "Private alert"
        decoded["user_id"] = 42

        self.assertEqual(
            build_apns_payload(),
            original,
        )

    def test_no_unverified_badge_or_background_execution_request(self):
        aps = json.loads(
            build_apns_payload()
        )["aps"]

        for field in (
            "badge",
            "content-available",
            "mutable-content",
        ):
            self.assertNotIn(field, aps)


if __name__ == "__main__":
    unittest.main()
