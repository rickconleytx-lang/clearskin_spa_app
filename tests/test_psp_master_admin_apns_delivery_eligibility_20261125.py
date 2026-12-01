"""Unit tests for the APNs delivery authorization gate."""

import unittest
from datetime import datetime, timezone

from services.psp_master_admin_apns_delivery_eligibility import (
    APNsDeliveryEligibilityError,
    select_eligible_apns_devices,
)


BUNDLE = "com.justpeachydata.PeachSuiteProMasterAdmin"


def device_row(**changes):
    values = {
        "device_id": 42,
        "installation_id": "00000000-0000-4000-8000-000000000042",
        "token_hmac": "a" * 64,
        "ciphertext": "synthetic-encrypted-token",
        "registered_version": 7,
        "registered_password_marker": None,
        "active": True,
        "role": "master_admin",
        "must_change_password": False,
        "current_version": 7,
        "password_changed_at": None,
    }
    values.update(changes)
    return tuple(values.values())


class RecordingCursor:
    def __init__(self, rows=()):
        self.rows = list(rows)
        self.account = (10,)
        self.statements = []

    def execute(self, statement, params=()):
        self.statements.append((statement, params))

    def fetchone(self):
        return self.account

    def fetchall(self):
        return self.rows


class APNsDeliveryEligibilityTests(unittest.TestCase):

    def check(self, rows=(), **overrides):
        cur = RecordingCursor(rows)
        values = {
            "user_id": 10,
            "api_environment": "local",
            "apns_environment": "development",
            "bundle_identifier": BUNDLE,
        }
        values.update(overrides)

        result = select_eligible_apns_devices(
            cur=cur, **values
        )
        return result, cur

    def test_authorized_device_returns_encrypted_token(self):
        result, cur = self.check([device_row()])
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["device_id"], 42)
        self.assertEqual(
            result[0]["device_token_ciphertext"],
            "synthetic-encrypted-token",
        )
        self.assertEqual(len(cur.statements), 2)

    def test_query_requires_enabled_and_unrevoked(self):
        _, cur = self.check()
        query, params = cur.statements[1]
        self.assertIn("d.push_enabled = TRUE", query)
        self.assertIn("d.revoked_at IS NULL", query)
        self.assertEqual(
            params, (10, "local", "development", BUNDLE)
        )

    def test_query_locks_device_and_account(self):
        _, cur = self.check()
        account_sql, account_params = cur.statements[0]

        self.assertIn("FROM public.users", account_sql)
        self.assertIn("FOR SHARE", account_sql)
        self.assertEqual(account_params, (10,))

        self.assertIn(
            "FOR UPDATE OF d", cur.statements[1][0]
        )

        self.assertNotIn(
            "FOR UPDATE OF d, u", cur.statements[1][0]
        )

        self.assertIn(
            "ORDER BY d.master_admin_apns_device_id",
            cur.statements[1][0],
        )

    def test_query_enforces_environment_and_bundle(self):
        _, cur = self.check()
        query = cur.statements[1][0]
        for marker in (
            "d.master_admin_user_id = %s",
            "d.api_environment = %s",
            "d.apns_environment = %s",
            "d.bundle_identifier = %s",
        ):
            self.assertIn(marker, query)

    def test_expired_session_is_not_delivery_requirement(self):
        _, cur = self.check()
        query = cur.statements[1][0]
        self.assertNotIn(
            "JOIN master_admin_api_sessions", query
        )
        self.assertNotIn(
            "absolute_expires_at", query
        )

    def test_inactive_account_revoked(self):
        self.assert_revoked(
            "account_inactive", active=False
        )

    def test_wrong_role_revoked(self):
        self.assert_revoked(
            "role_changed", role="owner"
        )

    def test_password_change_required_revoked(self):
        self.assert_revoked(
            "password_change_required",
            must_change_password=True,
        )

    def test_security_version_changed_revoked(self):
        self.assert_revoked(
            "security_version_changed",
            current_version=8,
        )

    def test_password_marker_changed_revoked(self):
        self.assert_revoked(
            "password_changed",
            password_changed_at=datetime(
                2026, 11, 25, tzinfo=timezone.utc
            ),
        )

    def test_valid_iso_password_marker(self):
        changed = datetime(
            2026, 11, 25, tzinfo=timezone.utc
        )
        result, cur = self.check([
            device_row(
                registered_password_marker=changed.isoformat(),
                password_changed_at=changed,
            )
        ])
        self.assertEqual(len(result), 1)
        self.assertEqual(len(cur.statements), 2)

    def test_malformed_version_revoked(self):
        self.assert_revoked(
            "invalid_security_snapshot",
            registered_version=None,
        )

    def test_null_active_account_revoked(self):
        self.assert_revoked(
            "account_inactive",
            active=None,
        )

    def test_invalid_user_id_rejected_without_query(self):
        for invalid in (None, 0, -1, True, "10"):
            with self.subTest(invalid=invalid):
                cur = RecordingCursor()
                with self.assertRaises(
                    APNsDeliveryEligibilityError
                ):
                    select_eligible_apns_devices(
                        cur=cur,
                        user_id=invalid,
                        api_environment="local",
                        apns_environment="development",
                        bundle_identifier=BUNDLE,
                    )
                self.assertEqual(cur.statements, [])

    def test_invalid_environment_rejected_without_query(self):
        for environment in ("", "production", "LIVE", None):
            with self.subTest(environment=environment):
                cur = RecordingCursor()
                with self.assertRaises(
                    APNsDeliveryEligibilityError
                ):
                    select_eligible_apns_devices(
                        cur=cur,
                        user_id=10,
                        api_environment=environment,
                        apns_environment="development",
                        bundle_identifier=BUNDLE,
                    )
                self.assertEqual(cur.statements, [])

    def test_blank_bundle_rejected(self):
        with self.assertRaises(
            APNsDeliveryEligibilityError
        ):
            self.check(bundle_identifier=" ")

    def test_multiple_devices_independently_checked(self):
        result, cur = self.check([
            device_row(device_id=42),
            device_row(device_id=43, active=False),
        ])
        self.assertEqual([x["device_id"] for x in result], [42])
        self.assertEqual(len(cur.statements), 3)
        self.assertEqual(
            cur.statements[2][1],
            ("account_inactive", 43, 10),
        )

    def test_malformed_result_fails_closed(self):
        cur = RecordingCursor([(42,)])
        with self.assertRaises(
            APNsDeliveryEligibilityError
        ):
            select_eligible_apns_devices(
                cur=cur,
                user_id=10,
                api_environment="local",
                apns_environment="development",
                bundle_identifier=BUNDLE,
            )

    def assert_revoked(self, reason, **changes):
        result, cur = self.check([
            device_row(**changes)
        ])
        self.assertEqual(result, [])
        self.assertEqual(len(cur.statements), 3)

        update, params = cur.statements[2]
        self.assertIn(
            "UPDATE master_admin_apns_devices", update
        )
        self.assertIn("push_enabled = FALSE", update)
        self.assertIn("revoked_at = NOW()", update)
        self.assertIn("revoked_reason = %s", update)
        self.assertEqual(params, (reason, 42, 10))


    def test_missing_account_blocks_before_device_query(self):
        cur = RecordingCursor([device_row()])
        cur.account = None

        result = select_eligible_apns_devices(
            cur=cur,
            user_id=10,
            api_environment="local",
            apns_environment="development",
            bundle_identifier=BUNDLE,
        )

        self.assertEqual(result, [])
        self.assertEqual(len(cur.statements), 1)
        self.assertIn(
            "FROM public.users", cur.statements[0][0]
        )


if __name__ == "__main__":
    unittest.main()
