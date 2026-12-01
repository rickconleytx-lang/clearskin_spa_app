import os
import unittest

from datetime import datetime, timezone
from functools import wraps
from unittest.mock import MagicMock, patch

from flask import Flask, g, jsonify, request

from services.psp_master_admin_notification_history_api import (
    create_master_admin_notification_history_blueprint,
)


BASE = "/api/master-admin/notifications"

STAMP = datetime(
    2026, 11, 26, 6, 0, tzinfo=timezone.utc
)


class NotificationHistoryTests(unittest.TestCase):

    def setUp(self):
        self.env = patch.dict(
            os.environ,
            {"PSP_APNS_API_ENVIRONMENT": "local"},
        )
        self.env.start()
        self.addCleanup(self.env.stop)

        self.conn = MagicMock()
        self.cur = self.conn.cursor.return_value
        self.factory = MagicMock(return_value=self.conn)

        self.authorization_patch = patch(
            "services.psp_master_admin_notification_history_api."
            "lock_authorized_session",
            return_value=True,
        )

        self.authorization_guard = self.authorization_patch.start()
        self.addCleanup(self.authorization_patch.stop)

        def auth_required(view):
            @wraps(view)
            def wrapped(*args, **kwargs):
                token = request.headers.get("Authorization")

                if token == "Bearer test-admin":
                    g.master_admin_api = {
                        "role": "master_admin",
                        "master_admin_user_id": 42,
                        "master_admin_api_session_id": 123,
                    }

                elif token == "Bearer test-admin-no-session":
                    g.master_admin_api = {
                        "role": "master_admin",
                        "master_admin_user_id": 42,
                    }

                elif token == "Bearer test-owner":
                    g.master_admin_api = {
                        "role": "owner",
                        "master_admin_user_id": 99,
                    }

                else:
                    return jsonify({
                        "success": False,
                        "error": "unauthorized",
                    }), 401

                return view(*args, **kwargs)

            return wrapped

        app = Flask(__name__)
        app.testing = True

        app.register_blueprint(
            create_master_admin_notification_history_blueprint(
                auth_required=auth_required,
                connection_factory=self.factory,
                session_inactivity_minutes=60,
            )
        )

        self.client = app.test_client()

        self.headers = {
            "Authorization": "Bearer test-admin"
        }

    def get(self, suffix=""):
        return self.client.get(
            BASE + suffix,
            headers=self.headers,
        )

    def post(self, suffix, **kwargs):
        return self.client.post(
            BASE + suffix,
            headers=self.headers,
            **kwargs,
        )

    def test_authentication_required(self):
        for method, suffix in (
            ("GET", ""),
            ("POST", "/10/read"),
            ("POST", "/read-all"),
        ):
            response = self.client.open(
                BASE + suffix,
                method=method,
            )
            self.assertEqual(response.status_code, 401)
            self.assertEqual(
                response.headers["Cache-Control"],
                "no-store",
            )

        self.factory.assert_not_called()

    def test_non_master_admin_rejected(self):
        response = self.client.get(
            BASE,
            headers={
                "Authorization": "Bearer test-owner"
            },
        )

        self.assertEqual(response.status_code, 403)
        self.factory.assert_not_called()

    def test_live_environment_blocked(self):
        with patch.dict(
            os.environ,
            {"PSP_APNS_API_ENVIRONMENT": "live"},
        ):
            response = self.get()

        self.assertEqual(response.status_code, 503)
        self.factory.assert_not_called()

    def test_missing_environment_blocked(self):
        with patch.dict(
            os.environ,
            {"PSP_APNS_API_ENVIRONMENT": ""},
        ):
            response = self.get()

        self.assertEqual(response.status_code, 503)
        self.factory.assert_not_called()

    def test_client_user_id_rejected(self):
        response = self.get("?user_id=99")

        self.assertEqual(response.status_code, 400)
        self.factory.assert_not_called()

    def test_invalid_page_parameters(self):
        for query in (
            "?limit=0",
            "?limit=101",
            "?limit=-1",
            "?limit=abc",
            "?limit=10&limit=20",
            "?before_id=0",
            "?before_id=9223372036854775808",
        ):
            with self.subTest(query=query):
                response = self.get(query)
                self.assertEqual(response.status_code, 400)

        self.factory.assert_not_called()

    def test_empty_notification_history(self):
        self.cur.fetchone.return_value = (0, 0)
        self.cur.fetchall.return_value = []

        response = self.get()

        self.assertEqual(response.status_code, 200)

        payload = response.get_json()

        self.assertEqual(payload["notifications"], [])
        self.assertEqual(payload["total_count"], 0)
        self.assertEqual(payload["unread_count"], 0)
        self.assertFalse(payload["has_more"])

        self.conn.commit.assert_called_once()

    def test_owner_filter_and_test_exclusion(self):
        self.cur.fetchone.return_value = (1, 1)

        self.cur.fetchall.return_value = [
            (
                10,
                "Backup Alert",
                "Review backup status.",
                "system_health",
                "ERROR",
                STAMP,
                None,
            )
        ]

        response = self.get()

        self.assertEqual(response.status_code, 200)

        payload = response.get_json()
        item = payload["notifications"][0]

        self.assertEqual(item["notification_id"], 10)
        self.assertFalse(item["is_read"])
        self.assertEqual(payload["unread_count"], 1)

        for call in self.cur.execute.call_args_list:
            sql, parameters = call.args

            self.assertIn(
                "master_admin_user_id = %s",
                sql,
            )

            self.assertIn(
                "RIGHT(COALESCE(source_related_type",
                sql,
            )

            self.assertEqual(parameters[0], 42)

        self.assertEqual(
            response.headers["Cache-Control"],
            "no-store",
        )

    def test_pagination(self):
        self.cur.fetchone.return_value = (2, 2)

        self.cur.fetchall.return_value = [
            (11, "New", "New alert", "security",
             "ERROR", STAMP, None),
            (10, "Old", "Old alert", "security",
             "ERROR", STAMP, None),
        ]

        response = self.get("?limit=1")
        payload = response.get_json()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(payload["notifications"]), 1)
        self.assertTrue(payload["has_more"])
        self.assertEqual(payload["next_before_id"], 11)

    def test_unknown_or_foreign_cursor_rejected(self):
        self.cur.fetchone.return_value = None

        response = self.get("?before_id=999")

        self.assertEqual(response.status_code, 400)
        self.conn.rollback.assert_called_once()
        self.conn.commit.assert_not_called()

        sql, parameters = self.cur.execute.call_args.args

        self.assertIn("master_admin_user_id = %s", sql)
        self.assertEqual(parameters, (42, 999))

    def test_mark_notification_read(self):
        self.cur.fetchone.return_value = (10, STAMP)

        response = self.post("/10/read")

        self.assertEqual(response.status_code, 200)

        payload = response.get_json()

        self.assertTrue(payload["is_read"])
        self.assertEqual(payload["read_at"], STAMP.isoformat())

        sql, parameters = self.cur.execute.call_args.args

        self.assertIn("master_admin_user_id = %s", sql)
        self.assertIn("COALESCE", sql)
        self.assertEqual(parameters, (42, 10))

        self.conn.commit.assert_called_once()

    def test_missing_or_foreign_notification(self):
        self.cur.fetchone.return_value = None

        response = self.post("/999/read")

        self.assertEqual(response.status_code, 404)
        self.conn.rollback.assert_called_once()
        self.conn.commit.assert_not_called()

    def test_read_request_rejects_body(self):
        response = self.post(
            "/10/read",
            json={"user_id": 99},
        )

        self.assertEqual(response.status_code, 400)
        self.factory.assert_not_called()

    def test_mark_all_read_owner_scope(self):
        self.cur.rowcount = 7

        response = self.post("/read-all")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.get_json()["marked_read_count"],
            7,
        )

        sql, parameters = self.cur.execute.call_args.args

        self.assertIn("master_admin_user_id = %s", sql)
        self.assertIn("notification_read_at IS NULL", sql)
        self.assertNotIn("acknowledged_at", sql)
        self.assertNotIn("master_admin_apns_deliveries", sql)
        self.assertEqual(parameters, (42,))

        self.conn.commit.assert_called_once()

    def test_mark_all_rejects_alternate_recipient(self):
        response = self.post("/read-all?user_id=99")

        self.assertEqual(response.status_code, 400)
        self.factory.assert_not_called()

    def test_database_failure_rolls_back(self):
        self.cur.execute.side_effect = RuntimeError(
            "Simulated internal database failure"
        )

        response = self.get()

        self.assertEqual(response.status_code, 503)

        self.assertNotIn(
            "Simulated internal database failure",
            response.get_data(as_text=True),
        )

        self.conn.rollback.assert_called_once()
        self.conn.commit.assert_not_called()
        self.cur.close.assert_called_once()
        self.conn.close.assert_called_once()


    def test_stale_session_rejects_all_history_operations(self):
        self.authorization_guard.return_value = False

        for method, suffix in (
            ("GET", ""),
            ("POST", "/10/read"),
            ("POST", "/read-all"),
        ):
            with self.subTest(method=method, suffix=suffix):
                response = self.client.open(
                    BASE + suffix,
                    method=method,
                    headers=self.headers,
                )

                self.assertEqual(response.status_code, 401)
                self.assertEqual(
                    response.get_json()["error"],
                    "session_invalid",
                )
                self.assertEqual(
                    response.headers["Cache-Control"],
                    "no-store",
                )

        self.cur.execute.assert_not_called()
        self.conn.commit.assert_not_called()
        self.assertEqual(self.conn.rollback.call_count, 3)

    def test_missing_session_identity_rejected(self):
        response = self.client.get(
            BASE,
            headers={
                "Authorization": "Bearer test-admin-no-session"
            },
        )

        self.assertEqual(response.status_code, 401)
        self.factory.assert_not_called()
        self.authorization_guard.assert_not_called()

    def test_authorization_guard_receives_trusted_identity(self):
        self.cur.fetchone.return_value = (0, 0)
        self.cur.fetchall.return_value = []

        response = self.get()

        self.assertEqual(response.status_code, 200)

        self.authorization_guard.assert_called_once_with(
            cur=self.cur,
            user_id=42,
            session_id=123,
            inactivity_minutes=60,
        )

    def test_authorization_database_failure_fails_closed(self):
        self.authorization_guard.side_effect = RuntimeError(
            "Synthetic authorization failure"
        )

        response = self.get()

        self.assertEqual(response.status_code, 503)
        self.assertNotIn(
            "Synthetic authorization failure",
            response.get_data(as_text=True),
        )

        self.cur.execute.assert_not_called()
        self.conn.rollback.assert_called_once()
        self.conn.commit.assert_not_called()


if __name__ == "__main__":
    unittest.main()
