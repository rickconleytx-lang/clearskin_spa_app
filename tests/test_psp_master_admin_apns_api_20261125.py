import functools
import os
import secrets
import unittest
import uuid
from unittest.mock import patch

from cryptography.fernet import Fernet
from flask import Flask, g, jsonify, request

from services.psp_master_admin_apns_api import (
    create_master_admin_apns_blueprint,
)


class DuplicateRegistration(Exception):
    pgcode = "23505"


class FakeCursor:
    def __init__(
        self, conflicts=(), duplicate=False,
        preference=(1, True, True, True, True, True),
    ):
        self.statements = []
        self.conflicts = list(conflicts)
        self.duplicate = duplicate
        self.preference = preference
        self.closed = False

    def execute(self, sql, params):
        self.statements.append((sql, params))
        if self.duplicate and "INSERT INTO" in sql:
            raise DuplicateRegistration()

    def fetchall(self):
        if "SELECT" in self.statements[-1][0]:
            return self.conflicts
        return []

    def fetchone(self):
        if "FROM public.master_admin_notification_settings" in self.statements[-1][0]:
            return self.preference
        if "FROM master_admin_api_sessions s" in self.statements[-1][0]:
            return (
                0, None, True, "master_admin", False, 0, None
            )
        return (101,)

    def close(self):
        self.closed = True


class FakeConnection:
    def __init__(self, **kwargs):
        self.cursor_obj = FakeCursor(**kwargs)
        self.autocommit = True
        self.commits = 0
        self.rollbacks = 0
        self.closed = False

    def cursor(self):
        return self.cursor_obj

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1

    def close(self):
        self.closed = True


class APNsAPITests(unittest.TestCase):
    def setUp(self):
        self.settings = patch.dict(os.environ, {
            "PSP_APNS_API_ENVIRONMENT": "local",
            "PSP_APNS_ENVIRONMENT": "development",
            "PSP_APNS_TOKEN_ENCRYPTION_KEY":
                Fernet.generate_key().decode(),
            "PSP_APNS_TOKEN_FINGERPRINT_KEY":
                secrets.token_hex(32),
        })
        self.settings.start()
        self.addCleanup(self.settings.stop)

        self.connections = []

        self.authorization_patch = patch(
            "services.psp_master_admin_apns_api."
            "lock_authorized_session",
            return_value=True,
        )

        self.authorization_guard = self.authorization_patch.start()
        self.addCleanup(self.authorization_patch.stop)
        self.connection_options = {}

        def connection_factory():
            conn = FakeConnection(**self.connection_options)
            self.connections.append(conn)
            return conn

        # Test-only authentication double.
        # Production must inject master_admin_api_required.
        def authenticated(fn):
            @functools.wraps(fn)
            def wrapped():
                if request.headers.get("Authorization") != \
                        "Bearer test-only":
                    return jsonify({
                        "success": False,
                        "error": "authentication_required",
                    }), 401

                g.master_admin_api = {
                    "role": "master_admin",
                    "master_admin_user_id": 10,
                    "master_admin_api_session_id": 20,
                }

                return fn()
            return wrapped

        self.app = Flask(__name__)
        self.app.config["TESTING"] = True

        self.app.register_blueprint(
            create_master_admin_apns_blueprint(
                auth_required=authenticated,
                connection_factory=connection_factory,
                session_inactivity_minutes=60,
            )
        )

        self.client = self.app.test_client()
        self.url = "/api/master-admin/apns/devices"
        self.headers = {
            "Authorization": "Bearer test-only",
        }
        self.installation = str(uuid.uuid4())
        self.payload = {
            "installation_id": self.installation,
            "device_token": "ab" * 32,
            "consent": True,
        }

    def register(self, payload=None, authenticated=True):
        return self.client.post(
            self.url,
            json=self.payload if payload is None else payload,
            headers=self.headers if authenticated else {},
        )

    def test_registration_requires_authentication(self):
        response = self.register(authenticated=False)
        self.assertEqual(response.status_code, 401)
        self.assertEqual(self.connections, [])

    def test_register_success(self):
        response = self.register()
        self.assertEqual(response.status_code, 201)
        self.assertTrue(response.json["success"])
        self.assertEqual(response.json["device"]["device_id"], 101)
        self.assertEqual(self.connections[0].commits, 1)
        self.assertTrue(self.connections[0].closed)

    def test_disabled_or_missing_push_preference_blocks_registration(self):
        for preference in (
            (1, False, True, True, True, True),
            None,
        ):
            with self.subTest(preference=preference):
                self.connection_options = {
                    "preference": preference,
                }

                response = self.register()

                self.assertEqual(response.status_code, 409)
                self.assertEqual(
                    response.json["error"],
                    "push_preference_disabled",
                )

                conn = self.connections[-1]

                self.assertEqual(conn.commits, 0)
                self.assertEqual(conn.rollbacks, 1)
                self.assertTrue(conn.closed)
                self.assertTrue(all(
                    sql.lstrip().startswith("SELECT")
                    for sql, _ in conn.cursor_obj.statements
                ))

    def test_owner_and_session_derived_from_authentication(self):
        self.register()
        statements = self.connections[0].cursor_obj.statements
        insert = [
            params for sql, params in statements
            if "INSERT INTO" in sql
        ][0]
        self.assertEqual(insert[0:2], (10, 20))

    def test_injected_user_id_rejected(self):
        payload = dict(self.payload, user_id=999)
        response = self.register(payload)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.connections, [])

    def test_registration_requires_consent(self):
        response = self.register(
            dict(self.payload, consent=False)
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.connections, [])

    def test_invalid_token_rejected_before_database(self):
        response = self.register(
            dict(self.payload, device_token="invalid")
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.connections, [])

    def test_no_environment_configuration_fails_closed(self):
        os.environ.pop("PSP_APNS_API_ENVIRONMENT")
        response = self.register()
        self.assertEqual(response.status_code, 503)
        self.assertEqual(self.connections, [])

    def test_missing_crypto_key_fails_closed(self):
        os.environ.pop("PSP_APNS_TOKEN_ENCRYPTION_KEY")
        response = self.register()
        self.assertEqual(response.status_code, 503)
        self.assertEqual(self.connections, [])

    def test_cross_owner_registration_conflict(self):
        self.connection_options = {
            "conflicts": [(88, 99)]
        }
        response = self.register()
        self.assertEqual(response.status_code, 409)
        self.assertEqual(self.connections[0].rollbacks, 1)

    def test_concurrent_unique_violation_returns_conflict(self):
        self.connection_options = {"duplicate": True}
        response = self.register()
        self.assertEqual(response.status_code, 409)
        self.assertEqual(self.connections[0].rollbacks, 1)

    def test_device_token_never_returned(self):
        response = self.register()
        self.assertNotIn(
            self.payload["device_token"],
            response.get_data(as_text=True),
        )
        self.assertEqual(
            response.headers["Cache-Control"], "no-store"
        )

    def test_disable_device(self):
        response = self.client.delete(
            self.url,
            json={"installation_id": self.installation},
            headers=self.headers,
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json["disabled"])
        sql, params = (
            self.connections[0].cursor_obj.statements[-1]
        )
        self.assertIn("master_admin_user_id = %s", sql)
        self.assertEqual(params[0], 10)
        self.assertEqual(params[2], "local")

    def test_disable_requires_authentication(self):
        response = self.client.delete(
            self.url,
            json={"installation_id": self.installation},
        )
        self.assertEqual(response.status_code, 401)
        self.assertEqual(self.connections, [])

    def test_disable_rejects_extra_identity_fields(self):
        response = self.client.delete(
            self.url,
            json={
                "installation_id": self.installation,
                "user_id": 999,
            },
            headers=self.headers,
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.connections, [])


    def test_stale_session_blocks_registration(self):
        self.authorization_guard.return_value = False

        response = self.register()

        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json["error"], "session_invalid")
        self.assertEqual(response.headers["Cache-Control"], "no-store")

        conn = self.connections[0]

        self.assertEqual(conn.cursor_obj.statements, [])
        self.assertEqual(conn.commits, 0)
        self.assertEqual(conn.rollbacks, 1)
        self.assertTrue(conn.closed)

    def test_stale_session_blocks_device_disable(self):
        self.authorization_guard.return_value = False

        response = self.client.delete(
            self.url,
            json={"installation_id": self.installation},
            headers=self.headers,
        )

        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json["error"], "session_invalid")
        self.assertEqual(response.headers["Cache-Control"], "no-store")

        conn = self.connections[0]

        self.assertEqual(conn.cursor_obj.statements, [])
        self.assertEqual(conn.commits, 0)
        self.assertEqual(conn.rollbacks, 1)
        self.assertTrue(conn.closed)

    def test_both_endpoints_use_trusted_authorization_identity(self):
        response = self.register()

        self.assertEqual(response.status_code, 201)

        self.authorization_guard.assert_called_once_with(
            cur=self.connections[0].cursor_obj,
            user_id=10,
            session_id=20,
            inactivity_minutes=60,
        )

        self.authorization_guard.reset_mock()

        response = self.client.delete(
            self.url,
            json={"installation_id": self.installation},
            headers=self.headers,
        )

        self.assertEqual(response.status_code, 200)

        self.authorization_guard.assert_called_once_with(
            cur=self.connections[1].cursor_obj,
            user_id=10,
            session_id=20,
            inactivity_minutes=60,
        )

    def test_authorization_failure_fails_closed(self):
        self.authorization_guard.side_effect = RuntimeError(
            "Synthetic authorization database failure"
        )

        response = self.register()

        self.assertEqual(response.status_code, 503)
        self.assertNotIn(
            "Synthetic authorization database failure",
            response.get_data(as_text=True),
        )

        conn = self.connections[0]

        self.assertEqual(conn.cursor_obj.statements, [])
        self.assertEqual(conn.commits, 0)
        self.assertEqual(conn.rollbacks, 1)
        self.assertTrue(conn.closed)


if __name__ == "__main__":
    unittest.main()
