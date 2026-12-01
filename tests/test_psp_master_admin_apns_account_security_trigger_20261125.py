"""Account-security APNs trigger migration contract tests.

Static tests only: no PostgreSQL or application imports.
"""

import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class APNsAccountSecurityTriggerTests(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.sql = (
            ROOT
            / "migrations/master_admin_apns_account_security_revocation_v1.sql"
        ).read_text()

        cls.base = (
            ROOT / "migrations/master_admin_apns_devices_v1.sql"
        ).read_text()

    def test_all_six_security_fields_trigger_revocation(self):
        fields = (
            "active",
            "role",
            "must_change_password",
            "security_session_version",
            "password_changed_at",
            "password_hash",
        )
        for field in fields:
            with self.subTest(field=field):
                self.assertIn(
                    "OLD." + field
                    + " IS DISTINCT FROM NEW." + field,
                    " ".join(self.sql.split()),
                )

    def test_trigger_uses_account_update_transition(self):
        self.assertIn(
            "AFTER UPDATE ON public.users", self.sql
        )
        self.assertIn("FOR EACH ROW", self.sql)
        self.assertIn("WHEN (", self.sql)

    def test_revoke_only_devices_of_changed_user(self):
        self.assertIn(
            "UPDATE public.master_admin_apns_devices",
            self.sql,
        )
        self.assertIn(
            "WHERE master_admin_user_id = NEW.user_id",
            self.sql,
        )

    def test_revocation_is_permanent_and_disabled(self):
        for fragment in (
            "push_enabled = FALSE",
            "revoked_at = NOW()",
            "revoked_reason = 'account_security_changed'",
            "AND revoked_at IS NULL",
        ):
            self.assertIn(fragment, self.sql)

        self.assertNotIn("push_enabled = TRUE", self.sql)
        self.assertNotIn("revoked_at = NULL", self.sql)

    def test_trigger_installs_idempotently(self):
        self.assertIn("IF NOT EXISTS (", self.sql)
        self.assertIn("FROM pg_trigger", self.sql)
        self.assertIn("CREATE TRIGGER", self.sql)
        self.assertNotIn("DROP TRIGGER", self.sql)

    def test_trigger_does_not_delete_devices(self):
        self.assertNotIn(
            "DELETE FROM public.master_admin_apns_devices",
            self.sql,
        )
        self.assertNotIn("DROP TABLE", self.sql)

    def test_base_schema_uses_device_owner_foreign_key(self):
        self.assertIn(
            "master_admin_user_id INTEGER NOT NULL",
            self.base,
        )
        self.assertIn(
            "REFERENCES users(user_id) ON DELETE CASCADE",
            self.base,
        )

    def test_no_delivery_or_external_requests(self):
        self.assertNotIn("https://", self.sql)
        self.assertNotIn("api.push.apple.com", self.sql)
        self.assertNotIn("http2", self.sql.lower())


if __name__ == "__main__":
    unittest.main()
