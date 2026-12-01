import functools
import os
import unittest
import uuid

from unittest.mock import MagicMock, patch
from flask import Flask, g, jsonify, request

from services.psp_master_admin_apns_api import (
    create_master_admin_apns_blueprint,
)

from services.psp_master_admin_apns_registration import (
    get_device_registration_status,
)

from services.psp_master_admin_apns_tokens import (
    APNsTokenError,
    BUNDLE_IDENTIFIER,
)


class APNsDeviceStatusTests(unittest.TestCase):

    def setUp(self):
        self.installation = str(uuid.uuid4())

        self.enabled = (
            1, True, True, True, True, True
        )

        self.disabled = (
            1, False, True, True, True, True
        )

        self.cur = MagicMock()

    def status(self, **changes):
        arguments = dict(
            cur=self.cur,
            user_id=10,
            session_id=20,
            installation_id=self.installation,
            api_environment="local",
            apns_environment="development",
        )

        arguments.update(changes)

        return get_device_registration_status(**arguments)

    def assert_read_only(self):
        for call in self.cur.execute.call_args_list:
            sql = call.args[0]

            self.assertTrue(
                sql.lstrip().startswith("SELECT")
            )

            for forbidden in (
                "INSERT INTO",
                "UPDATE ",
                "DELETE FROM",
                "device_token_ciphertext",
                "device_token_hmac",
            ):
                self.assertNotIn(
                    forbidden.lower(),
                    sql.lower(),
                )

    def test_active_registration_confirmed(self):
        self.cur.fetchone.side_effect = [
            self.enabled,
            (True,),
        ]

        self.assertEqual(self.status(), {
            "registered": True,
            "push_alerts_enabled": True,
        })

        self.assert_read_only()

    def test_revoked_or_missing_registration(self):
        self.cur.fetchone.side_effect = [
            self.enabled,
            (False,),
        ]

        self.assertEqual(self.status(), {
            "registered": False,
            "push_alerts_enabled": True,
        })

        self.assert_read_only()

    def test_disabled_push_preference(self):
        self.cur.fetchone.return_value = self.disabled

        self.assertEqual(self.status(), {
            "registered": False,
            "push_alerts_enabled": False,
        })

        self.assertEqual(
            self.cur.execute.call_count, 1
        )

        self.assert_read_only()

    def test_missing_push_preference(self):
        self.cur.fetchone.return_value = None

        self.assertEqual(self.status(), {
            "registered": False,
            "push_alerts_enabled": False,
        })

        self.assertEqual(
            self.cur.execute.call_count, 1
        )

        self.assert_read_only()

    def test_registration_query_security_scope(self):
        self.cur.fetchone.side_effect = [
            self.enabled,
            (True,),
        ]

        self.status()

        sql, params = self.cur.execute.call_args.args

        for condition in (
            "d.master_admin_user_id = %s",
            "d.master_admin_api_session_id = %s",
            "d.installation_id = %s::uuid",
            "d.api_environment = %s",
            "d.apns_environment = %s",
            "d.bundle_identifier = %s",
            "d.push_enabled = TRUE",
            "d.revoked_at IS NULL",
            "s.revoked_at IS NULL",
            "s.absolute_expires_at > clock_timestamp()",
            "d.registered_security_session_version",
            "s.security_session_version",
            "d.registered_password_changed_at_marker",
            "IS NOT DISTINCT FROM",
            "s.password_changed_at_marker",
        ):
            self.assertIn(condition, sql)

        self.assertEqual(params, (
            10,
            20,
            self.installation,
            "local",
            "development",
            BUNDLE_IDENTIFIER,
        ))

        self.assert_read_only()

    def test_invalid_installation_rejected(self):
        with self.assertRaises(APNsTokenError):
            self.status(
                installation_id="invalid"
            )

        self.cur.execute.assert_not_called()

    def test_invalid_environment_rejected(self):
        with self.assertRaises(APNsTokenError):
            self.status(
                api_environment="invalid"
            )

        self.cur.execute.assert_not_called()

    def test_malformed_status_fails_closed(self):
        for result in (None, (), (1,), ("true",)):
            with self.subTest(result=result):
                self.cur.fetchone.side_effect = [
                    self.enabled,
                    result,
                ]

                with self.assertRaises(RuntimeError):
                    self.status()

    def test_storage_failure_propagates(self):
        self.cur.execute.side_effect = RuntimeError(
            "Synthetic database failure"
        )

        with self.assertRaises(RuntimeError):
            self.status()


class APNsDeviceStatusAPITests(unittest.TestCase):

    def setUp(self):
        self.installation = str(uuid.uuid4())

        self.env = patch.dict(os.environ, {
            "PSP_APNS_API_ENVIRONMENT": "local",
            "PSP_APNS_ENVIRONMENT": "development",
        })

        self.env.start()
        self.addCleanup(self.env.stop)

        self.conn = MagicMock()
        self.cur = self.conn.cursor.return_value

        self.cur.fetchone.side_effect = [
            (1, True, True, True, True, True),
            (True,),
        ]

        self.factory = MagicMock(
            return_value=self.conn
        )

        guard = patch(
            "services.psp_master_admin_apns_api."
            "lock_authorized_session",
            return_value=True,
        )

        self.guard = guard.start()
        self.addCleanup(guard.stop)

        def authenticated(fn):
            @functools.wraps(fn)
            def wrapped():
                if request.headers.get(
                    "Authorization"
                ) != "Bearer test-only":
                    return jsonify(
                        success=False,
                        error="authentication_required",
                    ), 401

                g.master_admin_api = {
                    "role": "master_admin",
                    "master_admin_user_id": 10,
                    "master_admin_api_session_id": 20,
                }

                return fn()

            return wrapped

        app = Flask(__name__)
        app.config["TESTING"] = True

        app.register_blueprint(
            create_master_admin_apns_blueprint(
                auth_required=authenticated,
                connection_factory=self.factory,
                session_inactivity_minutes=60,
            )
        )

        self.client = app.test_client()

        self.url = (
            "/api/master-admin/apns/devices/status"
        )

    def status(
        self,
        payload=None,
        authenticated=True,
        query="",
    ):
        return self.client.post(
            self.url + query,
            json=(
                {"installation_id": self.installation}
                if payload is None else payload
            ),
            headers=(
                {"Authorization": "Bearer test-only"}
                if authenticated else {}
            ),
        )

    def test_authenticated_status_response(self):
        response = self.status()

        self.assertEqual(response.status_code, 200)

        self.assertEqual(response.json, {
            "success": True,
            "device": {
                "registered": True,
                "push_alerts_enabled": True,
            },
        })

        self.assertEqual(
            response.headers["Cache-Control"],
            "no-store",
        )

        self.guard.assert_called_once_with(
            cur=self.cur,
            user_id=10,
            session_id=20,
            inactivity_minutes=60,
        )

        self.conn.commit.assert_called_once()
        self.conn.close.assert_called_once()

    def test_revoked_status_response(self):
        self.cur.fetchone.side_effect = [
            (1, True, True, True, True, True),
            (False,),
        ]

        response = self.status()

        self.assertEqual(response.status_code, 200)

        self.assertFalse(
            response.json["device"]["registered"]
        )

        self.assertTrue(
            response.json["device"]["push_alerts_enabled"]
        )

    def test_account_opt_out_status_response(self):
        self.cur.fetchone.side_effect = [
            (1, False, True, True, True, True),
        ]

        response = self.status()

        self.assertEqual(response.status_code, 200)

        self.assertEqual(response.json["device"], {
            "registered": False,
            "push_alerts_enabled": False,
        })

        self.assertEqual(
            self.cur.execute.call_count, 1
        )

    def test_authentication_required(self):
        response = self.status(
            authenticated=False
        )

        self.assertEqual(response.status_code, 401)
        self.factory.assert_not_called()

    def test_stale_session_rejected(self):
        self.guard.return_value = False

        response = self.status()

        self.assertEqual(response.status_code, 401)
        self.assertEqual(
            response.json["error"],
            "session_invalid",
        )

        self.cur.execute.assert_not_called()
        self.conn.commit.assert_not_called()
        self.conn.rollback.assert_called_once()

    def test_injected_identity_rejected(self):
        response = self.status({
            "installation_id": self.installation,
            "user_id": 999,
        })

        self.assertEqual(response.status_code, 400)
        self.factory.assert_not_called()

    def test_query_parameters_rejected(self):
        response = self.status(
            query="?user_id=999"
        )

        self.assertEqual(response.status_code, 400)
        self.factory.assert_not_called()

    def test_invalid_installation_rejected(self):
        response = self.status({
            "installation_id": "invalid",
        })

        self.assertEqual(response.status_code, 400)
        self.factory.assert_not_called()

    def test_live_environment_blocked(self):
        os.environ[
            "PSP_APNS_API_ENVIRONMENT"
        ] = "live"

        response = self.status()

        self.assertEqual(response.status_code, 503)
        self.factory.assert_not_called()

    def test_production_apns_environment_blocked(self):
        os.environ[
            "PSP_APNS_ENVIRONMENT"
        ] = "production"

        response = self.status()

        self.assertEqual(response.status_code, 503)
        self.factory.assert_not_called()

    def test_storage_failure_is_not_unregistered(self):
        self.cur.execute.side_effect = RuntimeError(
            "Synthetic database failure"
        )

        response = self.status()

        self.assertEqual(response.status_code, 503)

        self.assertEqual(
            response.json["error"],
            "registration_status_unavailable",
        )

        self.assertNotIn("device", response.json)

        self.assertNotIn(
            "Synthetic database failure",
            response.get_data(as_text=True),
        )

        self.conn.commit.assert_not_called()
        self.conn.rollback.assert_called_once()


if __name__ == "__main__":
    unittest.main()
