"""Offline regression tests for APNs preference management."""

import unittest

from unittest.mock import MagicMock, patch

from services.psp_master_admin_apns_preferences import (
    APNsPreferenceError,
    get_push_preferences,
    set_push_preference,
)

MODULE = "services.psp_master_admin_apns_preferences"


class APNsPreferencesTests(unittest.TestCase):

    def setUp(self):
        self.cur = MagicMock()
        self.audit = MagicMock()

        self.verifier_patch = patch(
            MODULE + ".check_password_hash",
            return_value=True,
        )

        self.verifier = self.verifier_patch.start()
        self.addCleanup(self.verifier_patch.stop)

    def update(self, **changes):
        values = {
            "cur": self.cur,
            "user_id": 42,
            "enabled": True,
            "current_password": "synthetic-password",
            "audit": self.audit,
        }

        values.update(changes)

        return set_push_preference(**values)

    def prepare(self, existing, updated=None):
        self.cur.fetchone.side_effect = [
            ("synthetic-password-hash",),
            existing,
            updated,
        ]

    def test_missing_preferences_default_push_off(self):
        self.cur.fetchone.return_value = None

        result = get_push_preferences(
            cur=self.cur,
            user_id=42,
        )

        self.assertEqual(result, {
            "push_alerts_enabled": False,
            "security_alerts_enabled": True,
            "system_integration_alerts_enabled": True,
            "account_lockout_alerts_enabled": True,
            "system_health_alerts_enabled": True,
        })

    def test_read_returns_shared_category_preferences(self):
        self.cur.fetchone.return_value = (
            100, True, False, True, False, True
        )

        result = get_push_preferences(
            cur=self.cur,
            user_id=42,
        )

        self.assertTrue(result["push_alerts_enabled"])
        self.assertFalse(result["security_alerts_enabled"])
        self.assertFalse(result["account_lockout_alerts_enabled"])

        sql, params = self.cur.execute.call_args.args

        self.assertIn("FOR SHARE", sql)
        self.assertEqual(params, (42,))

    def test_invalid_input_rejected_without_sql(self):
        for changes in (
            {"user_id": True},
            {"user_id": 0},
            {"user_id": 2147483648},
            {"enabled": 1},
            {"enabled": "true"},
            {"current_password": None},
            {"current_password": "x" * 1025},
            {"audit": None},
        ):
            with self.subTest(changes=changes):
                with self.assertRaises(APNsPreferenceError):
                    self.update(**changes)

        self.cur.execute.assert_not_called()
        self.audit.assert_not_called()

    def test_unavailable_account_fails_closed(self):
        self.cur.fetchone.return_value = None

        with self.assertRaises(APNsPreferenceError):
            self.update()

        self.assertEqual(self.cur.execute.call_count, 1)
        self.verifier.assert_not_called()
        self.audit.assert_not_called()

    def test_enable_push_with_password_and_audit(self):
        self.prepare(
            (100, False, True, False, True, False),
            (100, True, True, False, True, False),
        )

        result = self.update()

        self.assertEqual(result["status"], "success")
        self.assertTrue(result["changed"])
        self.assertTrue(
            result["preferences"]["push_alerts_enabled"]
        )

        self.verifier.assert_called_once_with(
            "synthetic-password-hash",
            "synthetic-password",
        )

        self.audit.assert_called_once_with(
            cur=self.cur,
            user_id=42,
            setting_id=100,
            action="push_preference_changed",
            previous=False,
            requested=True,
        )

    def test_disable_push_requires_password(self):
        self.prepare(
            (100, True, True, True, True, True),
            (100, False, True, True, True, True),
        )

        result = self.update(enabled=False)

        self.assertTrue(result["changed"])
        self.assertFalse(
            result["preferences"]["push_alerts_enabled"]
        )

        self.verifier.assert_called_once()
        self.audit.assert_called_once()

    def test_incorrect_password_does_not_update(self):
        self.prepare(
            (100, False, True, True, True, True)
        )

        self.verifier.return_value = False

        result = self.update()

        self.assertEqual(result, {
            "status": "current_password_incorrect",
            "changed": False,
        })

        self.assertEqual(self.cur.execute.call_count, 2)

        self.audit.assert_called_once_with(
            cur=self.cur,
            user_id=42,
            setting_id=100,
            action="password_verification_failed",
            previous=False,
            requested=True,
        )

    def test_missing_password_cannot_enable_push(self):
        self.prepare(None)

        result = self.update(current_password="")

        self.assertEqual(
            result["status"],
            "current_password_incorrect",
        )

        self.verifier.assert_not_called()
        self.audit.assert_called_once()
        self.assertEqual(self.cur.execute.call_count, 2)

    def test_unchanged_preference_performs_no_write(self):
        self.prepare(
            (100, True, False, True, True, False)
        )

        result = self.update(current_password="")

        self.assertFalse(result["changed"])
        self.assertEqual(result["status"], "success")
        self.assertEqual(self.cur.execute.call_count, 2)

        self.verifier.assert_not_called()
        self.audit.assert_not_called()

    def test_first_opt_in_creates_settings_with_defaults(self):
        self.prepare(
            None,
            (101, True, True, True, True, True),
        )

        result = self.update()

        self.assertTrue(result["changed"])
        self.assertTrue(
            all(result["preferences"].values())
        )

        self.assertEqual(
            self.audit.call_args.kwargs["setting_id"],
            101,
        )

    def test_update_preserves_existing_settings_columns(self):
        self.prepare(
            (100, False, False, True, False, True),
            (100, True, False, True, False, True),
        )

        self.update()

        statements = [
            call.args[0]
            for call in self.cur.execute.call_args_list
        ]

        self.assertIn(
            "FOR NO KEY UPDATE",
            statements[0],
        )

        self.assertIn(
            "FOR UPDATE",
            statements[1],
        )

        sql = statements[2]

        update_clause = sql.split(
            "DO UPDATE SET", 1
        )[1].split("RETURNING", 1)[0]

        for forbidden in (
            "notification_email",
            "notification_phone",
            "email_alerts_enabled",
            "sms_alerts_enabled",
            "security_alerts_enabled",
            "system_integration_alerts_enabled",
            "account_lockout_alerts_enabled",
            "system_health_alerts_enabled",
        ):
            self.assertNotIn(forbidden, update_clause)

        self.assertEqual(
            self.cur.execute.call_args.args[1],
            (42, True, 42, 42),
        )

    def test_audit_failure_propagates_without_commit(self):
        self.prepare(
            (100, False, True, True, True, True),
            (100, True, True, True, True, True),
        )

        self.audit.side_effect = RuntimeError(
            "Synthetic audit failure"
        )

        with self.assertRaises(RuntimeError):
            self.update()

        self.cur.connection.commit.assert_not_called()
        self.cur.connection.rollback.assert_not_called()

    def test_invalid_stored_preferences_fail_closed(self):
        self.cur.fetchone.return_value = (
            100, 1, True, True, True, True
        )

        with self.assertRaises(APNsPreferenceError):
            get_push_preferences(
                cur=self.cur,
                user_id=42,
            )


if __name__ == "__main__":
    unittest.main()
