"""Offline backup notification integration regression tests."""

import ast
import os
import unittest

from pathlib import Path
from unittest.mock import MagicMock, patch

TARGET = (
    "services.psp_master_admin_apns_enqueue."
    "try_enqueue_new_alert_apns"
)


class APNsBackupIntegrationTests(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        path = (
            Path(__file__).resolve().parents[1]
            / "services/backup_monitoring.py"
        )

        tree = ast.parse(path.read_text())

        functions = [
            node for node in tree.body
            if isinstance(node, ast.FunctionDef)
            and node.name == "reserve_backup_notifications"
        ]

        if len(functions) != 1:
            raise AssertionError(
                "Expected backup reservation function not found"
            )

        namespace = {}

        exec(
            compile(
                ast.Module(
                    body=functions,
                    type_ignores=[],
                ),
                str(path),
                "exec",
            ),
            namespace,
        )

        cls.reserve = staticmethod(
            namespace["reserve_backup_notifications"]
        )

    def setUp(self):
        self.cur = MagicMock()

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

        self.enqueue_patch = patch(
            TARGET,
            return_value=2,
        )

        self.enqueue = self.enqueue_patch.start()
        self.addCleanup(self.enqueue_patch.stop)

    def prepare(
        self,
        settings=(True, True, True),
        transition="failure",
        notifications=True,
    ):
        row = (
            12,
            34,
            transition,
            "synthetic-source",
            "backup_failed",
            True,
            False,
        )

        self.cur.fetchall.side_effect = [
            [(42,)],
            [row] if notifications else [],
        ]

        self.cur.fetchone.side_effect = [
            settings,
            (100,),
        ]

    def matching(self, marker):
        return [
            call
            for call in self.cur.execute.call_args_list
            if marker in call.args[0]
        ]

    def verify_reserved(self):
        self.assertEqual(
            self.reserve(self.cur),
            {"status": "reserved", "reserved": 1},
        )

        self.cur.connection.commit.assert_not_called()
        self.cur.connection.rollback.assert_not_called()

        updates = self.matching(
            "UPDATE master_admin_backup_notifications"
        )

        self.assertEqual(len(updates), 1)
        self.assertEqual(updates[0].args[1], (100, 12))

    def test_backup_failure_enqueues(self):
        self.prepare()

        self.verify_reserved()

        self.enqueue.assert_called_once_with(
            cur=self.cur,
            user_id=42,
            alert_event_id=100,
        )

        event = self.matching(
            "INSERT INTO master_admin_alert_events"
        )[0]

        self.assertIn("ERROR", event.args[1])
        self.assertIn("backup_failure", event.args[1])

        deliveries = self.matching(
            "INSERT INTO master_admin_alert_deliveries"
        )

        self.assertEqual(
            [call.args[1] for call in deliveries],
            [(100, "email"), (100, "sms")],
        )

        self.assertEqual(
            self.matching("SET completed_at"),
            [],
        )

    def test_backup_recovery_enqueues(self):
        self.prepare(transition="recovery")

        self.verify_reserved()
        self.enqueue.assert_called_once()

        event = self.matching(
            "INSERT INTO master_admin_alert_events"
        )[0]

        self.assertIn("INFO", event.args[1])
        self.assertIn("backup_recovery", event.args[1])

    def test_local_history_without_email_or_sms(self):
        self.prepare(settings=(False, False, True))

        self.verify_reserved()

        self.enqueue.assert_called_once()

        self.assertEqual(
            self.matching(
                "INSERT INTO master_admin_alert_deliveries"
            ),
            [],
        )

        completed = self.matching("SET completed_at")

        self.assertEqual(len(completed), 1)
        self.assertEqual(completed[0].args[1], (100,))

    def test_missing_settings_support_local_history(self):
        self.prepare(settings=None)

        self.verify_reserved()

        self.enqueue.assert_called_once()

        self.assertEqual(
            self.matching(
                "INSERT INTO master_admin_alert_deliveries"
            ),
            [],
        )

    def test_disabled_system_health_category_preserved(self):
        self.prepare(settings=(True, True, False))

        self.assertEqual(
            self.reserve(self.cur),
            {"status": "preferences_disabled", "reserved": 0},
        )

        self.enqueue.assert_not_called()

        self.assertEqual(
            self.matching(
                "INSERT INTO master_admin_alert_events"
            ),
            [],
        )

    def test_nonlocal_disabled_channels_preserved(self):
        self.prepare(settings=(False, False, True))

        with patch.dict(
            os.environ,
            {"PSP_APNS_API_ENVIRONMENT": "live"},
        ):
            self.assertEqual(
                self.reserve(self.cur),
                {"status": "channels_disabled", "reserved": 0},
            )

        self.enqueue.assert_not_called()

    def test_nonlocal_missing_settings_preserved(self):
        self.prepare(settings=None)

        with patch.dict(
            os.environ,
            {"PSP_APNS_API_ENVIRONMENT": "live"},
        ):
            self.assertEqual(
                self.reserve(self.cur),
                {"status": "preferences_disabled", "reserved": 0},
            )

        self.enqueue.assert_not_called()

    def test_nonlocal_email_delivery_preserved(self):
        self.prepare(settings=(True, False, True))

        with patch.dict(
            os.environ,
            {"PSP_APNS_API_ENVIRONMENT": "live"},
        ):
            self.verify_reserved()

        self.enqueue.assert_not_called()

        deliveries = self.matching(
            "INSERT INTO master_admin_alert_deliveries"
        )

        self.assertEqual(
            [call.args[1] for call in deliveries],
            [(100, "email")],
        )

    def test_isolated_enqueue_failure_preserves_backup_alert(self):
        self.prepare()

        self.enqueue.return_value = None

        self.verify_reserved()

        self.assertEqual(
            len(self.matching(
                "INSERT INTO master_admin_alert_events"
            )),
            1,
        )

        self.assertEqual(
            len(self.matching(
                "INSERT INTO master_admin_alert_deliveries"
            )),
            2,
        )

    def test_no_pending_transitions_does_not_enqueue(self):
        self.prepare(notifications=False)

        self.assertEqual(
            self.reserve(self.cur),
            {"status": "reserved", "reserved": 0},
        )

        self.enqueue.assert_not_called()

        self.assertEqual(
            self.matching(
                "INSERT INTO master_admin_alert_events"
            ),
            [],
        )

        selection = self.matching(
            "FROM master_admin_backup_notifications n"
        )

        self.assertEqual(len(selection), 1)

        self.assertIn(
            "WHERE n.alert_event_id IS NULL",
            selection[0].args[0],
        )


if __name__ == "__main__":
    unittest.main()
