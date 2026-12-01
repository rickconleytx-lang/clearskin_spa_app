"""Regression tests for shared category cancellation."""

import ast
import unittest

from pathlib import Path
from unittest.mock import MagicMock

from services.psp_master_admin_apns_preferences import (
    APNsPreferenceError,
    cancel_disabled_category_deliveries,
)

ROOT = Path(__file__).resolve().parents[1]

CATEGORIES = {
    "security_alerts_enabled": "security",
    "system_integration_alerts_enabled": "system_integration",
    "account_lockout_alerts_enabled": "account_lockout",
    "system_health_alerts_enabled": "system_health",
}


class CategoryCancellationTests(unittest.TestCase):

    def setUp(self):
        self.cur = MagicMock()
        self.cur.fetchone.return_value = (True,)
        self.cur.rowcount = 2

        self.before = dict.fromkeys(CATEGORIES, True)

    def cancel(self, after, before=None):
        return cancel_disabled_category_deliveries(
            cur=self.cur,
            user_id=42,
            previous=(
                self.before if before is None else before
            ),
            updated=after,
        )

    def test_no_disabled_categories_performs_no_sql(self):
        self.assertEqual(
            self.cancel(self.before.copy()),
            0,
        )

        self.assertEqual(
            self.cancel(
                self.before.copy(),
                before=dict.fromkeys(CATEGORIES, False),
            ),
            0,
        )

        self.cur.execute.assert_not_called()

    def test_each_category_is_independently_scoped(self):
        for field, category in CATEGORIES.items():
            with self.subTest(category=category):
                self.cur.reset_mock()

                after = self.before.copy()
                after[field] = False

                self.assertEqual(self.cancel(after), 2)

                sql, params = self.cur.execute.call_args.args
                compact = " ".join(sql.split())

                self.assertEqual(
                    params,
                    (42, 42, [category]),
                )

                self.assertIn(
                    "e.master_admin_user_id = %s",
                    compact,
                )

                self.assertIn(
                    "device.master_admin_user_id = %s",
                    compact,
                )

                self.assertIn(
                    "e.alert_category = ANY(%s)",
                    compact,
                )

                self.assertIn(
                    "d.status IN ('pending', 'attempting')",
                    compact,
                )

                self.assertIn(
                    "WHEN d.status = 'pending' THEN 'skipped'",
                    compact,
                )

                self.assertIn("ELSE 'uncertain'", compact)

                self.assertIn(
                    "provider_reason = 'CategoryPreferenceDisabled'",
                    compact,
                )

                self.assertNotIn("attempt_count =", compact)
                self.assertNotIn("request_apns_id =", compact)
                self.assertNotIn("attempted_at =", compact)

                self.cur.connection.commit.assert_not_called()

    def test_multiple_disabled_categories(self):
        after = self.before.copy()

        after["security_alerts_enabled"] = False
        after["system_health_alerts_enabled"] = False

        self.cancel(after)

        self.assertEqual(
            self.cur.execute.call_args.args[1],
            (42, 42, ["security", "system_health"]),
        )

    def test_invalid_preferences_fail_closed(self):
        for invalid in (
            {},
            None,
            dict(self.before, security_alerts_enabled=1),
            dict(self.before, system_health_alerts_enabled=None),
        ):
            with self.subTest(invalid=invalid):
                with self.assertRaises(APNsPreferenceError):
                    self.cancel(invalid)

        self.cur.execute.assert_not_called()

    def test_existing_installation_without_apns_ledger(self):
        self.cur.fetchone.return_value = (False,)

        after = self.before.copy()
        after["security_alerts_enabled"] = False

        self.assertEqual(self.cancel(after), 0)
        self.assertEqual(self.cur.execute.call_count, 1)

    def test_unexpected_schema_result_fails_closed(self):
        self.cur.fetchone.return_value = None

        after = self.before.copy()
        after["security_alerts_enabled"] = False

        with self.assertRaises(APNsPreferenceError):
            self.cancel(after)

        self.assertEqual(self.cur.execute.call_count, 1)


class CategoryIntegrationSourceTests(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        source = (ROOT / "app.py").read_text()
        tree = ast.parse(source)

        cls.functions = {
            node.name: ast.get_source_segment(source, node)
            for node in tree.body
            if isinstance(node, ast.FunctionDef)
        }

    def test_both_update_paths_cancel_before_audit_and_commit(self):
        for name in (
            "master_admin_api_update_notification_settings",
            "my_profile",
        ):
            with self.subTest(function=name):
                source = self.functions[name]

                write = source.index(
                    "INSERT INTO master_admin_notification_settings"
                )

                cancel = source.index(
                    "cancel_disabled_category_deliveries("
                )

                audit = source.index("log_audit(", cancel)

                commit = source.index("conn.commit()", audit)

                self.assertLess(write, cancel)
                self.assertLess(cancel, audit)
                self.assertLess(audit, commit)

    def test_native_api_revalidates_before_read_or_write(self):
        for name in (
            "master_admin_api_notification_settings",
            "master_admin_api_update_notification_settings",
        ):
            with self.subTest(function=name):
                source = self.functions[name]

                authorization = source.index(
                    "lock_authorized_session("
                )

                first_query = source.index("cur.execute(")

                self.assertLess(
                    authorization,
                    first_query,
                )

                self.assertIn(
                    "master_admin_api_session_id",
                    source,
                )

                self.assertIn(
                    '"error": "session_invalid"',
                    source,
                )

                if name.endswith("update_notification_settings"):
                    self.assertIn(
                        "account_write=True",
                        source,
                    )


if __name__ == "__main__":
    unittest.main()
