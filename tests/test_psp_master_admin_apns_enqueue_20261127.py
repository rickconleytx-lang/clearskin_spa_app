"""Offline regression tests for APNs enqueue."""

import os
import unittest

from unittest.mock import MagicMock, patch

from services.psp_master_admin_apns_enqueue import (
    APNsEnqueueError,
    BUNDLE,
    apns_enqueue_enabled,
    enqueue_new_alert_apns,
    try_enqueue_new_alert_apns,
)

MODULE = "services.psp_master_admin_apns_enqueue"


class APNsEnqueueTests(unittest.TestCase):

    def setUp(self):
        self.env = patch.dict(
            os.environ,
            {
                "PSP_APNS_API_ENVIRONMENT": "local",
                "PSP_APNS_ENVIRONMENT": "development",
                "PSP_APNS_ENQUEUE_ENABLED": "1",
            },
            clear=True,
        )

        self.env.start()
        self.addCleanup(self.env.stop)

        self.cur = MagicMock()

        self.gate_patch = patch(
            MODULE + ".select_push_authorized_apns_devices",
            return_value=[],
        )

        self.gate = self.gate_patch.start()
        self.addCleanup(self.gate_patch.stop)

    def enqueue(self, **changes):
        values = {
            "cur": self.cur,
            "user_id": 10,
            "alert_event_id": 55,
        }

        values.update(changes)

        return enqueue_new_alert_apns(**values)

    def prepare(self, *extra, event=(10, "security", None)):
        self.cur.fetchone.side_effect = [
            (10,),
            event,
            *extra,
        ]

    def test_explicit_configuration_required(self):
        self.assertTrue(apns_enqueue_enabled())

        for name, value in (
            ("PSP_APNS_API_ENVIRONMENT", "live"),
            ("PSP_APNS_API_ENVIRONMENT", ""),
            ("PSP_APNS_ENVIRONMENT", "production"),
            ("PSP_APNS_ENVIRONMENT", ""),
            ("PSP_APNS_ENQUEUE_ENABLED", "0"),
            ("PSP_APNS_ENQUEUE_ENABLED", ""),
            ("PSP_APNS_ENQUEUE_ENABLED", "true"),
        ):
            with self.subTest(name=name, value=value):
                with patch.dict(os.environ, {name: value}):
                    self.assertFalse(
                        apns_enqueue_enabled()
                    )
                    self.assertEqual(self.enqueue(), 0)

        self.cur.execute.assert_not_called()
        self.gate.assert_not_called()

    def test_invalid_identifiers_rejected_before_sql(self):
        for field, invalid in (
            ("user_id", True),
            ("user_id", 0),
            ("user_id", 2147483648),
            ("alert_event_id", "55"),
            ("alert_event_id", 0),
            ("alert_event_id", 9223372036854775808),
        ):
            with self.subTest(field=field):
                with self.assertRaises(APNsEnqueueError):
                    self.enqueue(**{field: invalid})

        self.cur.execute.assert_not_called()

    def test_missing_account_rejected(self):
        self.cur.fetchone.return_value = None

        with self.assertRaises(APNsEnqueueError):
            self.enqueue()

        self.assertEqual(self.cur.execute.call_count, 1)
        self.gate.assert_not_called()

    def test_missing_event_rejected(self):
        self.prepare(event=None)

        with self.assertRaises(APNsEnqueueError):
            self.enqueue()

        self.gate.assert_not_called()

    def test_foreign_event_rejected(self):
        self.prepare(event=(99, "security", None))

        with self.assertRaises(APNsEnqueueError):
            self.enqueue()

        self.gate.assert_not_called()

    def test_test_alert_excluded(self):
        self.prepare(
            event=(10, "security", "master_admin_test")
        )

        self.assertEqual(self.enqueue(), 0)
        self.gate.assert_not_called()

    def test_no_authorized_devices_creates_no_deliveries(self):
        self.prepare()

        self.assertEqual(self.enqueue(), 0)
        self.assertEqual(self.cur.execute.call_count, 2)

    def test_persisted_category_and_environment_used(self):
        self.prepare(
            event=(10, "system_health", "backup_recovery")
        )

        self.enqueue()

        self.gate.assert_called_once_with(
            cur=self.cur,
            user_id=10,
            alert_category="system_health",
            api_environment="local",
            apns_environment="development",
            bundle_identifier=BUNDLE,
        )

    def test_account_and_event_locked_in_order(self):
        self.prepare()
        self.enqueue()

        calls = self.cur.execute.call_args_list

        self.assertIn("FROM public.users", calls[0].args[0])
        self.assertIn("FOR SHARE", calls[0].args[0])

        self.assertIn(
            "FROM public.master_admin_alert_events",
            calls[1].args[0],
        )

        self.assertIn("FOR UPDATE", calls[1].args[0])

    def test_multiple_devices_and_duplicate_prevention(self):
        self.prepare((101,), None)

        self.gate.return_value = [
            {"device_id": 88},
            {"device_id": 77},
            {"device_id": 77},
        ]

        self.assertEqual(self.enqueue(), 1)

        inserts = self.cur.execute.call_args_list[2:]

        self.assertEqual(len(inserts), 2)

        self.assertEqual(inserts[0].args[1], (55, 77))
        self.assertEqual(inserts[1].args[1], (55, 88))

        for call in inserts:
            self.assertIn("ON CONFLICT", call.args[0])
            self.assertIn("DO NOTHING", call.args[0])

    def test_invalid_device_rejected_before_insert(self):
        self.prepare()

        self.gate.return_value = [
            {"device_id": 77},
            {"device_id": True},
        ]

        with self.assertRaises(APNsEnqueueError):
            self.enqueue()

        self.assertEqual(self.cur.execute.call_count, 2)

    def test_database_error_propagates(self):
        self.cur.execute.side_effect = RuntimeError(
            "Synthetic database failure"
        )

        with self.assertRaises(RuntimeError):
            self.enqueue()

        self.gate.assert_not_called()

    def test_service_does_not_end_transaction(self):
        self.prepare((101,))

        self.gate.return_value = [
            {"device_id": 77}
        ]

        self.assertEqual(self.enqueue(), 1)

        self.cur.commit.assert_not_called()
        self.cur.rollback.assert_not_called()
        self.cur.close.assert_not_called()

        self.cur.connection.commit.assert_not_called()
        self.cur.connection.rollback.assert_not_called()


    def test_protected_enqueue_disabled_performs_no_sql(self):
        with patch.dict(
            os.environ,
            {"PSP_APNS_ENQUEUE_ENABLED": "0"},
        ):
            result = try_enqueue_new_alert_apns(
                cur=self.cur,
                user_id=10,
                alert_event_id=55,
            )

        self.assertEqual(result, 0)
        self.cur.execute.assert_not_called()

    def test_protected_enqueue_releases_successful_savepoint(self):
        with patch(
            MODULE + ".enqueue_new_alert_apns",
            return_value=2,
        ) as enqueue:

            result = try_enqueue_new_alert_apns(
                cur=self.cur,
                user_id=10,
                alert_event_id=55,
            )

        self.assertEqual(result, 2)

        enqueue.assert_called_once_with(
            cur=self.cur,
            user_id=10,
            alert_event_id=55,
        )

        statements = [
            call.args[0]
            for call in self.cur.execute.call_args_list
        ]

        self.assertEqual(statements, [
            "SAVEPOINT psp_apns_enqueue",
            "RELEASE SAVEPOINT psp_apns_enqueue",
        ])

        self.cur.connection.commit.assert_not_called()

    def test_protected_enqueue_failure_rolls_back_savepoint(self):
        with patch(
            MODULE + ".enqueue_new_alert_apns",
            side_effect=RuntimeError(
                "Sensitive synthetic error message"
            ),
        ), patch("builtins.print") as log:

            result = try_enqueue_new_alert_apns(
                cur=self.cur,
                user_id=10,
                alert_event_id=55,
            )

        self.assertIsNone(result)

        statements = [
            call.args[0]
            for call in self.cur.execute.call_args_list
        ]

        self.assertEqual(statements, [
            "SAVEPOINT psp_apns_enqueue",
            "ROLLBACK TO SAVEPOINT psp_apns_enqueue",
            "RELEASE SAVEPOINT psp_apns_enqueue",
        ])

        log.assert_called_once_with(
            "[MASTER ADMIN APNS ENQUEUE ERROR] RuntimeError",
            flush=True,
        )

        self.cur.connection.commit.assert_not_called()
        self.cur.connection.rollback.assert_not_called()

    def test_failed_savepoint_recovery_propagates(self):
        self.cur.execute.side_effect = [
            None,
            RuntimeError("Synthetic savepoint recovery failure"),
        ]

        with patch(
            MODULE + ".enqueue_new_alert_apns",
            side_effect=ValueError(
                "Synthetic enqueue failure"
            ),
        ):
            with self.assertRaisesRegex(
                RuntimeError,
                "savepoint recovery failure",
            ):
                try_enqueue_new_alert_apns(
                    cur=self.cur,
                    user_id=10,
                    alert_event_id=55,
                )

        self.cur.connection.commit.assert_not_called()


if __name__ == "__main__":
    unittest.main()
