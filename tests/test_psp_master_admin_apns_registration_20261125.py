import secrets
import unittest
import uuid

from cryptography.fernet import Fernet

from services.psp_master_admin_apns_tokens import (
    APNsTokenVault,
)
from services.psp_master_admin_apns_registration import (
    APNsRegistrationError,
    APNsPushDisabledError,
    disable_device,
    register_device,
    revoke_session_devices,
)


class RecordingCursor:
    """Records SQL operations without connecting to PostgreSQL."""

    def __init__(
        self, conflicts=(), one=(101,), snapshot=None,
        preference=(1, True, True, True, True, True),
    ):
        self.statements = []
        self.conflicts = list(conflicts)
        self.one = one
        self.preference = preference
        self.snapshot = (
            snapshot if snapshot is not None
            else (0, None, True, "master_admin", False, 0, None)
        )

    def execute(self, sql, params):
        self.statements.append((sql, params))

    def fetchall(self):
        if "SELECT" in self.statements[-1][0]:
            return self.conflicts
        return [(101,)] if self.one else []

    def fetchone(self):
        if "FROM public.master_admin_notification_settings" in self.statements[-1][0]:
            return self.preference
        if "FROM master_admin_api_sessions s" in self.statements[-1][0]:
            return self.snapshot
        return self.one


class APNsRegistrationTests(unittest.TestCase):
    def setUp(self):
        self.vault = APNsTokenVault(
            Fernet.generate_key().decode(),
            secrets.token_hex(32),
        )
        self.installation = str(uuid.uuid4())
        self.token = "ab" * 32

    def register(self, cur=None, **changes):
        cur = cur or RecordingCursor()
        values = dict(
            cur=cur,
            vault=self.vault,
            user_id=10,
            session_id=20,
            installation_id=self.installation,
            device_token=self.token,
            api_environment="local",
            apns_environment="development",
            consent=True,
        )
        values.update(changes)
        return register_device(**values), cur

    def test_registration_creates_enabled_device(self):
        result, cur = self.register()
        self.assertEqual(result["device_id"], 101)
        self.assertTrue(result["push_enabled"])
        self.assertIn("INSERT INTO", cur.statements[-1][0])

    def test_no_plaintext_token_in_sql_parameters(self):
        _, cur = self.register()
        for _, params in cur.statements:
            self.assertNotIn(self.token, repr(params))

    def test_refuses_registration_without_consent(self):
        cur = RecordingCursor()
        with self.assertRaises(APNsRegistrationError):
            self.register(cur, consent=False)
        self.assertEqual(cur.statements, [])

    def test_disabled_account_push_blocks_registration(self):
        cur = RecordingCursor(
            preference=(1, False, True, True, True, True)
        )

        with self.assertRaises(APNsPushDisabledError):
            self.register(cur)

        self.assertEqual(len(cur.statements), 2)
        self.assertTrue(all(
            sql.lstrip().startswith("SELECT")
            for sql, _ in cur.statements
        ))

    def test_missing_preference_blocks_registration(self):
        cur = RecordingCursor(preference=None)

        with self.assertRaises(APNsPushDisabledError):
            self.register(cur)

        self.assertEqual(len(cur.statements), 2)
        self.assertTrue(all(
            sql.lstrip().startswith("SELECT")
            for sql, _ in cur.statements
        ))

    def test_refuses_invalid_authenticated_identity(self):
        for field, value in (
            ("user_id", 0),
            ("user_id", "10"),
            ("session_id", True),
            ("session_id", None),
        ):
            with self.subTest(field=field):
                cur = RecordingCursor()
                with self.assertRaises(APNsRegistrationError):
                    self.register(cur, **{field: value})
                self.assertEqual(cur.statements, [])

    def test_other_users_registration_is_not_taken_over(self):
        cur = RecordingCursor(conflicts=[(88, 99)])
        with self.assertRaisesRegex(
            APNsRegistrationError, "conflict"
        ):
            self.register(cur)
        self.assertEqual(len(cur.statements), 3)

    def test_prior_own_registration_is_revoked(self):
        cur = RecordingCursor(conflicts=[(88, 10)])
        self.register(cur)
        self.assertEqual(len(cur.statements), 5)
        self.assertIn("revoked_reason = 'replaced'",
                      cur.statements[3][0])

    def test_disable_scopes_to_owner_and_environment(self):
        cur = RecordingCursor()
        self.assertTrue(disable_device(
            cur=cur,
            user_id=10,
            installation_id=self.installation,
            api_environment="live",
        ))
        sql, params = cur.statements[-1]
        self.assertIn("master_admin_user_id = %s", sql)
        self.assertIn("api_environment = %s", sql)
        self.assertEqual(params[0], 10)
        self.assertEqual(params[2], "live")

    def test_disable_is_idempotent(self):
        cur = RecordingCursor(one=None)
        self.assertFalse(disable_device(
            cur=cur,
            user_id=10,
            installation_id=self.installation,
            api_environment="local",
        ))

    def test_logout_revoke_scopes_to_session_and_owner(self):
        cur = RecordingCursor()
        count = revoke_session_devices(
            cur=cur, user_id=10, session_id=20
        )
        self.assertEqual(count, 1)
        sql, params = cur.statements[-1]
        self.assertIn("master_admin_api_session_id = %s", sql)
        self.assertEqual(params, (10, 20))


    def test_security_snapshot_is_server_derived(self):
        cur = RecordingCursor(
            snapshot=(7, None, True, "master_admin", False, 7, None)
        )
        result, cur = self.register(cur)
        self.assertTrue(result["push_enabled"])
        insert_sql, params = cur.statements[-1]
        self.assertIn(
            "registered_security_session_version", insert_sql
        )
        self.assertIn(
            "registered_password_changed_at_marker", insert_sql
        )
        self.assertEqual(params[:4], (10, 20, 7, None))

    def test_missing_session_snapshot_rejected(self):
        cur = RecordingCursor(snapshot=())
        with self.assertRaises(APNsRegistrationError):
            self.register(cur)
        self.assertEqual(len(cur.statements), 1)

    def test_inactive_account_rejected(self):
        cur = RecordingCursor(
            snapshot=(0, None, False, "master_admin", False, 0, None)
        )
        with self.assertRaises(APNsRegistrationError):
            self.register(cur)
        self.assertEqual(len(cur.statements), 1)

    def test_role_change_rejected(self):
        cur = RecordingCursor(
            snapshot=(0, None, True, "owner", False, 0, None)
        )
        with self.assertRaises(APNsRegistrationError):
            self.register(cur)
        self.assertEqual(len(cur.statements), 1)

    def test_required_password_change_rejected(self):
        cur = RecordingCursor(
            snapshot=(0, None, True, "master_admin", True, 0, None)
        )
        with self.assertRaises(APNsRegistrationError):
            self.register(cur)
        self.assertEqual(len(cur.statements), 1)

    def test_security_version_change_rejected(self):
        cur = RecordingCursor(
            snapshot=(3, None, True, "master_admin", False, 4, None)
        )
        with self.assertRaises(APNsRegistrationError):
            self.register(cur)
        self.assertEqual(len(cur.statements), 1)

    def test_password_marker_change_rejected(self):
        cur = RecordingCursor(
            snapshot=(
                0,
                "2026-11-24T00:00:00+00:00",
                True,
                "master_admin",
                False,
                0,
                None,
            )
        )
        with self.assertRaises(APNsRegistrationError):
            self.register(cur)
        self.assertEqual(len(cur.statements), 1)

    def test_snapshot_query_checks_session_revocation_and_expiry(self):
        _, cur = self.register()
        query, params = cur.statements[0]
        self.assertIn("s.revoked_at IS NULL", query)
        self.assertIn("s.absolute_expires_at > NOW()", query)
        self.assertIn("FOR SHARE OF s, u", query)
        self.assertEqual(params, (20, 10))

    def test_invalid_disable_environment_rejected(self):
        cur = RecordingCursor()
        with self.assertRaises(ValueError):
            disable_device(
                cur=cur,
                user_id=10,
                installation_id=self.installation,
                api_environment="production",
            )
        self.assertEqual(cur.statements, [])

    def test_token_rotation_replaces_existing_record(self):
        cur = RecordingCursor(conflicts=[(88, 10)])
        self.register(cur, device_token="cd" * 32)
        self.assertIn(
            "UPDATE master_admin_apns_devices",
            cur.statements[3][0],
        )
        self.assertIn(
            "INSERT INTO master_admin_apns_devices",
            cur.statements[4][0],
        )


if __name__ == "__main__":
    unittest.main()
