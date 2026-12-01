"""Offline tests for authenticated APNs preference endpoints."""

import os
import unittest

from functools import wraps
from unittest.mock import MagicMock, patch

from flask import Flask, g, jsonify, request

from services import psp_master_admin_apns_api as api


URL = "/api/master-admin/apns/preferences"

PREFERENCES = {
    "push_alerts_enabled": True,
    "security_alerts_enabled": True,
    "system_integration_alerts_enabled": False,
    "account_lockout_alerts_enabled": True,
    "system_health_alerts_enabled": True,
}


class APNsPreferencesAPITests(unittest.TestCase):

    def setUp(self):
        self.conn = MagicMock()
        self.cur = self.conn.cursor.return_value
        self.factory = MagicMock(return_value=self.conn)
        self.audit = MagicMock()

        environment = patch.dict(
            os.environ,
            {
                "PSP_APNS_API_ENVIRONMENT": "local",
                "PSP_APNS_ENVIRONMENT": "development",
            },
            clear=True,
        )

        environment.start()
        self.addCleanup(environment.stop)

        self.authorize = self.start_patch(
            "lock_authorized_session",
            return_value=True,
        )

        self.reader = self.start_patch(
            "get_push_preferences",
            return_value=PREFERENCES.copy(),
        )

        self.writer = self.start_patch(
            "set_push_preference",
            return_value={
                "status": "success",
                "changed": True,
                "preferences": PREFERENCES.copy(),
            },
        )

        self.client = self.make_client(self.audit)

    def start_patch(self, name, **kwargs):
        patcher = patch.object(api, name, **kwargs)
        mocked = patcher.start()
        self.addCleanup(patcher.stop)
        return mocked

    def make_client(self, audit):
        app = Flask(__name__)
        app.testing = True

        def auth_required(view):
            @wraps(view)
            def wrapper(*args, **kwargs):
                if request.headers.get("Authorization") != (
                    "Bearer synthetic-test-session"
                ):
                    return jsonify({
                        "success": False,
                        "error": "unauthorized",
                    }), 401

                g.master_admin_api = {
                    "role": "master_admin",
                    "master_admin_user_id": 42,
                    "master_admin_api_session_id": 100,
                }

                return view(*args, **kwargs)

            return wrapper

        app.register_blueprint(
            api.create_master_admin_apns_blueprint(
                auth_required=auth_required,
                connection_factory=self.factory,
                session_inactivity_minutes=60,
                audit_log=audit,
            )
        )

        return app.test_client()

    def call(self, method="GET", payload=None, client=None,
             authenticated=True, suffix=""):
        headers = {}

        if authenticated:
            headers["Authorization"] = (
                "Bearer synthetic-test-session"
            )

        kwargs = {"headers": headers}

        if payload is not None:
            kwargs["json"] = payload

        response = (client or self.client).open(
            URL + suffix,
            method=method,
            **kwargs,
        )

        self.assertEqual(
            response.headers.get("Cache-Control"),
            "no-store",
        )

        return response

    def put(self, **changes):
        payload = {
            "push_alerts_enabled": True,
            "current_password": "synthetic-password",
        }

        payload.update(changes)

        return self.call("PUT", payload)

    def test_read_uses_authenticated_identity(self):
        response = self.call()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json["preferences"],
            PREFERENCES,
        )

        self.authorize.assert_called_once_with(
            cur=self.cur,
            user_id=42,
            session_id=100,
            inactivity_minutes=60,
        )

        self.reader.assert_called_once_with(
            cur=self.cur,
            user_id=42,
        )

        self.conn.commit.assert_called_once()
        self.audit.assert_not_called()

    def test_update_uses_account_write_lock_and_existing_audit(self):
        def update(**kwargs):
            self.cur.fetchone.return_value = (7,)

            kwargs["audit"](
                cur=self.cur,
                user_id=42,
                setting_id=101,
                action="push_preference_changed",
                previous=False,
                requested=True,
            )

            return {
                "status": "success",
                "changed": True,
                "preferences": PREFERENCES.copy(),
            }

        self.writer.side_effect = update

        response = self.put()

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json["changed"])

        self.authorize.assert_called_once_with(
            cur=self.cur,
            user_id=42,
            session_id=100,
            inactivity_minutes=60,
            account_write=True,
        )

        self.assertEqual(
            self.writer.call_args.kwargs["user_id"],
            42,
        )

        self.audit.assert_called_once()

        audit = self.audit.call_args.kwargs

        self.assertEqual(audit["cur"], self.cur)
        self.assertEqual(audit["spa_id"], 7)
        self.assertEqual(audit["user_id"], 42)
        self.assertEqual(audit["record_id"], 101)
        self.assertEqual(audit["old_value"], "false")
        self.assertEqual(audit["new_value"], "true")

        self.assertNotIn(
            "synthetic-password",
            repr(self.audit.call_args),
        )

        self.conn.commit.assert_called_once()

    def test_incorrect_password_audit_is_committed(self):
        def update(**kwargs):
            self.cur.fetchone.return_value = (7,)

            kwargs["audit"](
                cur=self.cur,
                user_id=42,
                setting_id=None,
                action="password_verification_failed",
                previous=False,
                requested=True,
            )

            return {
                "status": "current_password_incorrect",
                "changed": False,
            }

        self.writer.side_effect = update

        response = self.put()

        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.json["error"],
            "current_password_incorrect",
        )

        self.assertEqual(
            self.audit.call_args.kwargs["action_type"],
            "master_admin_notification_change_failed",
        )

        self.assertNotIn(
            "synthetic-password",
            repr(self.audit.call_args),
        )

        self.conn.commit.assert_called_once()

    def test_unchanged_preference_does_not_require_audit(self):
        self.writer.return_value = {
            "status": "success",
            "changed": False,
            "preferences": PREFERENCES.copy(),
        }

        response = self.put(current_password="")

        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json["changed"])
        self.audit.assert_not_called()

    def test_stale_session_blocks_reads_and_writes(self):
        self.authorize.return_value = False

        self.assertEqual(self.call().status_code, 401)
        self.assertEqual(self.put().status_code, 401)

        self.reader.assert_not_called()
        self.writer.assert_not_called()
        self.conn.commit.assert_not_called()

        self.assertEqual(self.conn.rollback.call_count, 2)

    def test_authentication_required(self):
        self.assertEqual(
            self.call(authenticated=False).status_code,
            401,
        )

        self.assertEqual(
            self.call(
                "PUT",
                {
                    "push_alerts_enabled": True,
                    "current_password": "synthetic-password",
                },
                authenticated=False,
            ).status_code,
            401,
        )

        self.factory.assert_not_called()

    def test_invalid_payload_and_identity_fields_rejected(self):
        valid = {
            "push_alerts_enabled": True,
            "current_password": "synthetic-password",
        }

        for payload in (
            {},
            {"push_alerts_enabled": True},
            dict(valid, user_id=99),
            dict(valid, session_id=99),
            dict(valid, security_alerts_enabled=False),
            dict(valid, push_alerts_enabled=1),
            dict(valid, current_password=None),
            dict(valid, current_password="x" * 1025),
        ):
            with self.subTest(payload=payload):
                self.assertEqual(
                    self.call("PUT", payload).status_code,
                    400,
                )

        self.assertEqual(
            self.call(suffix="?user_id=99").status_code,
            400,
        )

        self.factory.assert_not_called()

    def test_nonlocal_or_missing_configuration_blocked(self):
        for changes in (
            {"PSP_APNS_API_ENVIRONMENT": "live"},
            {"PSP_APNS_API_ENVIRONMENT": ""},
            {"PSP_APNS_ENVIRONMENT": "production"},
            {"PSP_APNS_ENVIRONMENT": ""},
        ):
            with self.subTest(changes=changes):
                with patch.dict(os.environ, changes):
                    self.assertEqual(
                        self.call().status_code, 503
                    )

                    self.assertEqual(
                        self.put().status_code, 503
                    )

        self.factory.assert_not_called()

    def test_audit_failure_rolls_back_preference_update(self):
        self.audit.side_effect = RuntimeError(
            "Synthetic audit storage failure"
        )

        def update(**kwargs):
            self.cur.fetchone.return_value = (7,)

            kwargs["audit"](
                cur=self.cur,
                user_id=42,
                setting_id=101,
                action="push_preference_changed",
                previous=False,
                requested=True,
            )

        self.writer.side_effect = update

        response = self.put()

        self.assertEqual(response.status_code, 503)
        self.conn.rollback.assert_called_once()
        self.conn.commit.assert_not_called()

    def test_missing_audit_dependency_blocks_writes(self):
        client = self.make_client(None)

        response = self.call(
            "PUT",
            {
                "push_alerts_enabled": True,
                "current_password": "synthetic-password",
            },
            client=client,
        )

        self.assertEqual(response.status_code, 503)

        self.factory.assert_not_called()
        self.writer.assert_not_called()

    def test_authorization_storage_failure_fails_closed(self):
        self.authorize.side_effect = RuntimeError(
            "Synthetic authorization storage failure"
        )

        response = self.put()

        self.assertEqual(response.status_code, 503)

        self.writer.assert_not_called()
        self.conn.rollback.assert_called_once()
        self.conn.commit.assert_not_called()


if __name__ == "__main__":
    unittest.main()
