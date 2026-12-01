"""Regression tests for preference write authorization."""

import unittest

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

from services.psp_master_admin_session_authorization import (
    lock_authorized_session,
)


class PreferenceAuthorizationTests(unittest.TestCase):

    def setUp(self):
        self.cur = MagicMock()
        self.now = datetime.now(timezone.utc)

        self.session = (
            1,
            None,
            self.now - timedelta(minutes=1),
            self.now + timedelta(hours=1),
            None,
        )

        self.account = (
            True,
            "master_admin",
            False,
            1,
            None,
        )

    def prepare(self):
        self.cur.fetchone.side_effect = [
            self.session,
            self.account,
            (self.now,),
        ]

    def authorize(self, **changes):
        values = {
            "cur": self.cur,
            "user_id": 42,
            "session_id": 100,
            "inactivity_minutes": 60,
        }

        values.update(changes)

        return lock_authorized_session(**values)

    def statements(self):
        return [
            " ".join(call.args[0].split())
            for call in self.cur.execute.call_args_list
        ]

    def test_existing_callers_retain_shared_locks(self):
        self.prepare()

        self.assertTrue(self.authorize())

        statements = self.statements()

        self.assertIn("FOR SHARE", statements[0])
        self.assertIn("FOR SHARE", statements[1])
        self.assertNotIn(
            "FOR NO KEY UPDATE",
            statements[1],
        )

    def test_explicit_read_mode_retains_shared_account_lock(self):
        self.prepare()

        self.assertTrue(
            self.authorize(account_write=False)
        )

        self.assertIn(
            "FOR SHARE",
            self.statements()[1],
        )

    def test_write_mode_locks_session_then_account(self):
        self.prepare()

        self.assertTrue(
            self.authorize(account_write=True)
        )

        statements = self.statements()

        self.assertIn(
            "FROM public.master_admin_api_sessions",
            statements[0],
        )

        self.assertIn("FOR SHARE", statements[0])

        self.assertIn(
            "FROM public.users",
            statements[1],
        )

        self.assertIn(
            "FOR NO KEY UPDATE",
            statements[1],
        )

        self.assertEqual(
            statements[2],
            "SELECT clock_timestamp()",
        )

    def test_invalid_lock_mode_rejected_before_sql(self):
        for invalid in (None, 1, "true", "FOR UPDATE"):
            with self.subTest(invalid=invalid):
                with self.assertRaises(ValueError):
                    self.authorize(
                        account_write=invalid
                    )

        self.cur.execute.assert_not_called()

    def test_revoked_session_cannot_acquire_account_write_lock(self):
        self.cur.fetchone.side_effect = [
            self.session[:4] + (self.now,)
        ]

        self.assertFalse(
            self.authorize(account_write=True)
        )

        self.assertEqual(
            self.cur.execute.call_count,
            1,
        )

    def test_changed_security_version_rejected_in_write_mode(self):
        self.account = (
            True,
            "master_admin",
            False,
            2,
            None,
        )

        self.prepare()

        self.assertFalse(
            self.authorize(account_write=True)
        )

    def test_expired_session_rejected_in_write_mode(self):
        self.session = (
            1,
            None,
            self.now - timedelta(minutes=1),
            self.now - timedelta(seconds=1),
            None,
        )

        self.prepare()

        self.assertFalse(
            self.authorize(account_write=True)
        )


if __name__ == "__main__":
    unittest.main()
