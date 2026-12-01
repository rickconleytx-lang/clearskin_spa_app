"""Unit tests for APNs push preference authorization."""

import unittest
from unittest.mock import Mock, patch

from services.psp_master_admin_apns_push_authorization import (
    APNsPushAuthorizationError,
    select_push_authorized_apns_devices,
)

TARGET = (
    "services.psp_master_admin_apns_push_authorization."
    "select_eligible_apns_devices"
)

CATEGORIES = (
    "security",
    "system_integration",
    "account_lockout",
    "system_health",
)


def cursor_with_settings(settings):
    cur = Mock()
    cur.fetchone.side_effect = [(10,), settings]
    return cur


def authorize(cur, category="security", user_id=10):
    return select_push_authorized_apns_devices(
        cur=cur,
        user_id=user_id,
        alert_category=category,
        api_environment="local",
        apns_environment="development",
        bundle_identifier=(
            "com.justpeachydata.PeachSuiteProMasterAdmin"
        ),
    )


class APNsPushAuthorizationTests(unittest.TestCase):

    def test_missing_settings_fail_closed(self):
        cur = cursor_with_settings(None)
        with patch(TARGET) as gate:
            self.assertEqual(authorize(cur), [])
            gate.assert_not_called()

    def test_push_channel_disabled(self):
        cur = cursor_with_settings(
            (False, True, True, True, True)
        )
        with patch(TARGET) as gate:
            self.assertEqual(authorize(cur), [])
            gate.assert_not_called()

    def test_each_disabled_category_blocks(self):
        for index, category in enumerate(CATEGORIES, 1):
            with self.subTest(category=category):
                values = [True] * 5
                values[index] = False
                cur = cursor_with_settings(tuple(values))
                with patch(TARGET) as gate:
                    self.assertEqual(
                        authorize(cur, category),
                        [],
                    )
                    gate.assert_not_called()

    def test_each_enabled_category_allows_eligibility(self):
        for category in CATEGORIES:
            with self.subTest(category=category):
                cur = cursor_with_settings(
                    (True, True, True, True, True)
                )
                candidates = [{"device_id": 42}]
                with patch(
                    TARGET,
                    return_value=candidates,
                ) as gate:
                    self.assertIs(
                        authorize(cur, category),
                        candidates,
                    )
                    gate.assert_called_once()

    def test_other_disabled_categories_do_not_block(self):
        cur = cursor_with_settings(
            (True, True, False, False, False)
        )
        with patch(
            TARGET,
            return_value=[{"device_id": 99}],
        ) as gate:
            result = authorize(cur, "security")
            self.assertEqual(result, [{"device_id": 99}])
            gate.assert_called_once()

    def test_malformed_settings_row_fails_closed(self):
        cur = cursor_with_settings((True, True))
        with patch(TARGET) as gate:
            with self.assertRaises(
                APNsPushAuthorizationError
            ):
                authorize(cur)
            gate.assert_not_called()

    def test_truthy_nonboolean_values_do_not_enable(self):
        for values in (
            (1, True, True, True, True),
            (True, "yes", True, True, True),
        ):
            with self.subTest(values=values):
                cur = cursor_with_settings(values)
                with patch(TARGET) as gate:
                    self.assertEqual(authorize(cur), [])
                    gate.assert_not_called()

    def test_invalid_user_ids_rejected_before_sql(self):
        for user_id in (
            None, 0, -1, True, 10.0, "10"
        ):
            with self.subTest(user_id=user_id):
                cur = cursor_with_settings(
                    (True, True, True, True, True)
                )
                with self.assertRaises(
                    APNsPushAuthorizationError
                ):
                    authorize(cur, user_id=user_id)
                cur.execute.assert_not_called()

    def test_invalid_categories_rejected_before_sql(self):
        for category in (
            None, "", "security ", "unknown",
            "security' OR TRUE", 1
        ):
            with self.subTest(category=category):
                cur = cursor_with_settings(
                    (True, True, True, True, True)
                )
                with self.assertRaises(
                    APNsPushAuthorizationError
                ):
                    authorize(cur, category)
                cur.execute.assert_not_called()

    def test_preferences_are_parameterized_and_locked(self):
        cur = cursor_with_settings(
            (True, True, True, True, True)
        )
        with patch(TARGET, return_value=[]):
            authorize(cur)

        self.assertEqual(cur.execute.call_count, 2)

        account_sql, account_params = (
            cur.execute.call_args_list[0].args
        )

        self.assertIn("FROM public.users", account_sql)
        self.assertIn("FOR SHARE", account_sql)
        self.assertEqual(account_params, (10,))

        statement, params = (
            cur.execute.call_args_list[1].args
        )
        self.assertIn("FOR SHARE", statement)
        self.assertIn("WHERE user_id = %s", statement)
        self.assertEqual(params, (10,))
        self.assertIn("push_alerts_enabled", statement)
        self.assertIn("system_health_alerts_enabled", statement)

    def test_service_does_not_end_transaction(self):
        cur = cursor_with_settings(
            (True, True, True, True, True)
        )
        with patch(TARGET, return_value=[]):
            authorize(cur)

        cur.commit.assert_not_called()
        cur.rollback.assert_not_called()
        cur.close.assert_not_called()

    def test_device_eligibility_error_propagates(self):
        cur = cursor_with_settings(
            (True, True, True, True, True)
        )
        with patch(
            TARGET,
            side_effect=RuntimeError(
                "synthetic eligibility failure"
            ),
        ):
            with self.assertRaises(RuntimeError):
                authorize(cur)


    def test_missing_account_blocks_preference_and_device_queries(self):
        cur = Mock()
        cur.fetchone.return_value = None

        with patch(TARGET) as gate:
            self.assertEqual(authorize(cur), [])
            gate.assert_not_called()

        cur.execute.assert_called_once()

        sql, params = cur.execute.call_args.args

        self.assertIn("FROM public.users", sql)
        self.assertIn("FOR SHARE", sql)
        self.assertEqual(params, (10,))


if __name__ == "__main__":
    unittest.main()
