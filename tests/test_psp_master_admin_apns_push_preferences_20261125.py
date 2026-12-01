"""Static tests for APNs push-preference migration."""

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class APNsPushPreferenceTests(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.sql = (
            ROOT / "migrations/master_admin_apns_push_preference_v1.sql"
        ).read_text()

        cls.existing = (
            ROOT / "migrations/master_admin_notification_settings_v1.sql"
        ).read_text()

        cls.compact = " ".join(cls.sql.split())

    def test_existing_settings_table_is_targeted(self):
        self.assertIn(
            "ALTER TABLE public.master_admin_notification_settings",
            self.sql,
        )

    def test_only_push_preference_added(self):
        self.assertIn(
            "ADD COLUMN IF NOT EXISTS push_alerts_enabled",
            self.compact,
        )
        self.assertEqual(
            self.compact.count("ADD COLUMN"),
            1,
        )

    def test_push_defaults_off(self):
        self.assertIn(
            "push_alerts_enabled BOOLEAN NOT NULL DEFAULT FALSE",
            self.compact,
        )

    def test_push_is_not_nullable(self):
        self.assertIn(
            "BOOLEAN NOT NULL",
            self.sql,
        )

    def test_existing_column_is_validated(self):
        for marker in (
            "pg_attribute",
            "pg_attrdef",
            "pg_get_expr",
            "a.attnotnull",
            "pg_catalog.bool",
            "column_ok IS DISTINCT FROM TRUE",
        ):
            with self.subTest(marker=marker):
                self.assertIn(marker, self.sql)

    def test_migration_is_repeat_safe(self):
        self.assertIn(
            "ADD COLUMN IF NOT EXISTS",
            self.sql,
        )
        self.assertNotIn("DROP COLUMN", self.sql)
        self.assertNotIn("DROP TABLE", self.sql)

    def test_existing_preferences_are_independent(self):
        for column in (
            "email_alerts_enabled",
            "sms_alerts_enabled",
        ):
            with self.subTest(column=column):
                self.assertIn(column, self.existing)
                self.assertNotIn(
                    "SET " + column,
                    self.sql,
                )

    def test_four_existing_alert_categories_unchanged(self):
        for column in (
            "security_alerts_enabled",
            "system_integration_alerts_enabled",
            "account_lockout_alerts_enabled",
            "system_health_alerts_enabled",
        ):
            with self.subTest(column=column):
                self.assertIn(column, self.existing)
                self.assertNotIn(
                    "SET " + column,
                    self.sql,
                )

    def test_does_not_force_existing_opt_in(self):
        self.assertNotIn(
            "UPDATE public.master_admin_notification_settings",
            self.sql,
        )
        self.assertNotIn(
            "SET push_alerts_enabled = TRUE",
            self.sql,
        )

    def test_no_delivery_engine_or_apple_requests(self):
        for forbidden in (
            "api.push.apple.com",
            "master_admin_apns_deliveries",
            "device_token_ciphertext",
            "http2",
        ):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, self.sql)


if __name__ == "__main__":
    unittest.main()
