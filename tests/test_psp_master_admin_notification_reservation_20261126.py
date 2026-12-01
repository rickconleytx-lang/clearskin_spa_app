import ast
import os
import unittest

from pathlib import Path
from unittest.mock import MagicMock, patch


class NotificationReservationTests(unittest.TestCase):

    def setUp(self):
        path = Path(__file__).resolve().parents[1] / "app.py"

        tree = ast.parse(path.read_text())

        names = {
            "_reserve_master_admin_alert",
            "_complete_master_admin_alert_if_terminal",
        }

        functions = [
            node for node in tree.body
            if isinstance(node, ast.FunctionDef)
            and node.name in names
        ]

        self.assertEqual(len(functions), 2)

        self.conn = MagicMock()
        self.cur = self.conn.cursor.return_value

        self.cur.fetchall.return_value = [(42,)]

        namespace = {
            "get_db_connection": MagicMock(
                return_value=self.conn
            ),
            "_master_admin_alert_context": MagicMock(
                return_value={}
            ),
            "_master_admin_alert_content": MagicMock(
                return_value={
                    "title": "Test Alert",
                    "message": "Test message",
                }
            ),
        }

        module = ast.Module(
            body=functions,
            type_ignores=[],
        )

        exec(
            compile(module, str(path), "exec"),
            namespace,
        )

        self.reserve = namespace[
            "_reserve_master_admin_alert"
        ]

        self.classification = {
            "alert_category": "security",
            "alert_key": "test_alert",
            "fingerprint": "a" * 64,
            "severity": "ERROR",
            "source_category": "SECURITY",
            "source_related_type": None,
            "cooldown_minutes": 60,
        }

        self.env = patch.dict(
            os.environ,
            {"PSP_APNS_API_ENVIRONMENT": "local"},
        )

        self.env.start()
        self.addCleanup(self.env.stop)

    def run_reservation(self):
        return self.reserve(
            source_log_id=12,
            classification=self.classification,
        )

    def statements(self):
        return [
            " ".join(call.args[0].split())
            for call in self.cur.execute.call_args_list
        ]

    def prepare(self, settings):
        self.cur.fetchone.side_effect = [
            None,
            settings,
            None,
            (100,),
        ]

    def test_local_history_without_email_or_sms(self):
        self.prepare(
            (False, False, True, True, True, True)
        )

        result = self.run_reservation()

        self.assertEqual(result["status"], "reserved")
        self.assertEqual(result["channels"], [])

        statements = self.statements()

        self.assertTrue(any(
            "INSERT INTO master_admin_alert_events" in sql
            for sql in statements
        ))

        self.assertFalse(any(
            "INSERT INTO master_admin_alert_deliveries" in sql
            for sql in statements
        ))

        self.assertTrue(any(
            "UPDATE master_admin_alert_events" in sql
            and "completed_at" in sql
            for sql in statements
        ))

        self.conn.commit.assert_called_once()

    def test_default_preferences_support_local_history(self):
        self.prepare(None)

        result = self.run_reservation()

        self.assertEqual(result["status"], "reserved")
        self.assertEqual(result["channels"], [])

    def test_existing_delivery_channels_preserved(self):
        for email, sms, expected in (
            (True, False, ["email"]),
            (False, True, ["sms"]),
            (True, True, ["email", "sms"]),
        ):
            with self.subTest(email=email, sms=sms):
                self.conn.reset_mock()

                self.prepare(
                    (email, sms, True, True, True, True)
                )

                result = self.run_reservation()

                self.assertEqual(
                    result["status"], "reserved"
                )

                self.assertEqual(
                    result["channels"], expected
                )

                deliveries = [
                    call.args[1]
                    for call in self.cur.execute.call_args_list
                    if "INSERT INTO master_admin_alert_deliveries"
                    in call.args[0]
                ]

                self.assertEqual(
                    deliveries,
                    [(100, channel) for channel in expected],
                )

                self.assertFalse(any(
                    "UPDATE master_admin_alert_events" in sql
                    for sql in self.statements()
                ))

                self.conn.commit.assert_called_once()

    def test_disabled_alert_category_preserved(self):
        self.cur.fetchone.side_effect = [
            None,
            (False, False, False, True, True, True),
        ]

        result = self.run_reservation()

        self.assertEqual(
            result["status"], "category_disabled"
        )

        self.conn.rollback.assert_called_once()
        self.conn.commit.assert_not_called()

    def test_cooldown_preserved(self):
        self.cur.fetchone.side_effect = [
            None,
            (False, False, True, True, True, True),
            (99,),
        ]

        result = self.run_reservation()

        self.assertEqual(
            result["status"], "cooldown_active"
        )

        self.conn.commit.assert_not_called()

    def test_duplicate_source_preserved(self):
        self.cur.fetchone.side_effect = [(99,)]

        result = self.run_reservation()

        self.assertEqual(
            result["status"], "already_reserved"
        )

        self.conn.commit.assert_not_called()

    def test_nonlocal_legacy_behavior_preserved(self):
        for environment in ("live", "", "unknown"):
            with self.subTest(environment=environment):
                self.conn.reset_mock()

                self.cur.fetchone.side_effect = [
                    None,
                    (False, False, True, True, True, True),
                ]

                with patch.dict(
                    os.environ,
                    {"PSP_APNS_API_ENVIRONMENT": environment},
                ):
                    result = self.run_reservation()

                self.assertEqual(
                    result["status"], "channels_disabled"
                )

                self.conn.rollback.assert_called_once()
                self.conn.commit.assert_not_called()


    def test_local_reservation_invokes_protected_apns_enqueue(self):
        self.prepare(
            (False, False, True, True, True, True)
        )

        with patch(
            "services.psp_master_admin_apns_enqueue."
            "try_enqueue_new_alert_apns",
            return_value=2,
        ) as enqueue:

            result = self.run_reservation()

        self.assertEqual(result["status"], "reserved")
        self.assertEqual(result["channels"], [])

        enqueue.assert_called_once_with(
            cur=self.cur,
            user_id=42,
            alert_event_id=100,
        )

        self.conn.commit.assert_called_once()

    def test_apns_failure_preserves_existing_delivery_reservations(self):
        self.prepare(
            (True, True, True, True, True, True)
        )

        with patch(
            "services.psp_master_admin_apns_enqueue."
            "try_enqueue_new_alert_apns",
            return_value=None,
        ) as enqueue:

            result = self.run_reservation()

        self.assertEqual(result["status"], "reserved")
        self.assertEqual(result["channels"], ["email", "sms"])

        enqueue.assert_called_once()

        deliveries = [
            call.args[1]
            for call in self.cur.execute.call_args_list
            if "INSERT INTO master_admin_alert_deliveries"
                in call.args[0]
        ]

        self.assertEqual(deliveries, [
            (100, "email"),
            (100, "sms"),
        ])

        self.conn.commit.assert_called_once()

    def test_nonlocal_reservation_never_invokes_apns_enqueue(self):
        self.prepare(
            (True, False, True, True, True, True)
        )

        with patch.dict(
            os.environ,
            {"PSP_APNS_API_ENVIRONMENT": "live"},
        ), patch(
            "services.psp_master_admin_apns_enqueue."
            "try_enqueue_new_alert_apns",
        ) as enqueue:

            result = self.run_reservation()

        self.assertEqual(result["status"], "reserved")
        self.assertEqual(result["channels"], ["email"])

        enqueue.assert_not_called()
        self.conn.commit.assert_called_once()


if __name__ == "__main__":
    unittest.main()
