"""Static APNs delivery-ledger security contract tests."""

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class APNsDeliveryLedgerTests(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.sql = (
            ROOT / "migrations/master_admin_apns_delivery_ledger_v1.sql"
        ).read_text()
        cls.compact = " ".join(cls.sql.split())
        cls.existing = (
            ROOT / "migrations/master_admin_alerting_v1.sql"
        ).read_text()

    def test_existing_email_sms_channels_preserved(self):
        self.assertIn(
            "CREATE TABLE IF NOT EXISTS master_admin_alert_deliveries",
            self.existing,
        )
        self.assertIn("'email'", self.existing)
        self.assertIn("'sms'", self.existing)
        self.assertNotIn(
            "ALTER TABLE master_admin_alert_deliveries",
            self.sql,
        )

    def test_separate_apns_delivery_table(self):
        self.assertIn(
            "public.master_admin_apns_deliveries",
            self.sql,
        )
        self.assertIn(
            "master_admin_alert_event_id BIGINT NOT NULL",
            self.sql,
        )
        self.assertIn(
            "master_admin_apns_device_id BIGINT NOT NULL",
            self.sql,
        )

    def test_one_delivery_per_alert_and_device(self):
        self.assertIn(
            "uq_psp_apns_delivery_event_device",
            self.sql,
        )
        self.assertIn(
            "UNIQUE ( master_admin_alert_event_id, "
            "master_admin_apns_device_id )",
            self.compact,
        )

    def test_explicit_lifecycle_states(self):
        for state in (
            "'pending'",
            "'attempting'",
            "'accepted'",
            "'rejected'",
            "'skipped'",
            "'uncertain'",
        ):
            with self.subTest(state=state):
                self.assertIn(state, self.sql)

    def test_single_attempt_and_correlation_id(self):
        self.assertIn(
            "attempt_count IN (0, 1)",
            self.sql,
        )
        self.assertIn(
            "request_apns_id UUID UNIQUE",
            self.sql,
        )
        self.assertIn(
            "attempt_count = 1",
            self.sql,
        )

    def test_accepted_is_not_assumed_delivered(self):
        self.assertIn(
            "It does NOT prove delivery to a device",
            self.sql,
        )
        self.assertIn(
            "(status = 'accepted') = (accepted_at IS NOT NULL)",
            self.compact,
        )

    def test_uncertain_and_terminal_no_auto_retry(self):
        self.assertIn(
            "'accepted', 'rejected', 'skipped', 'uncertain'",
            self.compact,
        )
        self.assertIn(
            "Terminal APNs delivery cannot be reopened",
            self.sql,
        )
        self.assertIn(
            "OLD.status = 'pending'",
            self.sql,
        )

    def test_guard_enforces_same_account(self):
        self.assertIn(
            "event_owner IS DISTINCT FROM device_owner",
            self.sql,
        )
        self.assertIn(
            "NEW.master_admin_alert_event_id",
            self.sql,
        )
        self.assertIn(
            "NEW.master_admin_apns_device_id",
            self.sql,
        )

    def test_no_push_tokens_or_payloads_in_ledger(self):
        for forbidden in (
            "device_token_hmac",
            "device_token_ciphertext",
            "notification_payload",
            "payload_json",
            "private_key",
        ):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, self.sql)

    def test_idempotent_installation_and_no_send(self):
        self.assertIn(
            "CREATE TABLE IF NOT EXISTS",
            self.sql,
        )
        self.assertIn(
            "CREATE INDEX IF NOT EXISTS",
            self.sql,
        )
        self.assertIn(
            "IF NOT EXISTS (",
            self.sql,
        )
        self.assertIn(
            "FROM pg_trigger",
            self.sql,
        )
        self.assertNotIn(
            "DROP TABLE",
            self.sql,
        )
        self.assertNotIn(
            "api.push.apple.com",
            self.sql,
        )


if __name__ == "__main__":
    unittest.main()
