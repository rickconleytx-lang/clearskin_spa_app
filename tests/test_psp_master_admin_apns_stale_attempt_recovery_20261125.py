"""Security tests for APNs stale-attempt recovery."""

import unittest
from pathlib import Path
from unittest.mock import MagicMock

from services.psp_master_admin_apns_stale_attempt_recovery import (
    APNsStaleAttemptRecoveryError,
    reconcile_stale_apns_attempts,
)

MODULE_FILE = (
    Path(__file__).resolve().parents[1]
    / "services/psp_master_admin_apns_stale_attempt_recovery.py"
)


def cursor_with_rows(rows=()):
    cur = MagicMock()
    cur.connection.autocommit = False
    cur.fetchall.return_value = list(rows)
    return cur


def recover(cur, **kwargs):
    return reconcile_stale_apns_attempts(
        cur=cur,
        **kwargs,
    )


class APNsStaleAttemptRecoveryTests(unittest.TestCase):

    def test_requires_valid_cursor(self):
        for invalid in (None, object(), 3, "cursor"):
            with self.subTest(invalid=invalid):
                with self.assertRaises(
                    APNsStaleAttemptRecoveryError
                ):
                    recover(invalid)

    def test_requires_explicit_transaction(self):
        cur = cursor_with_rows()
        cur.connection.autocommit = True

        with self.assertRaises(
            APNsStaleAttemptRecoveryError
        ):
            recover(cur)

        cur.execute.assert_not_called()

    def test_invalid_age_thresholds_rejected(self):
        for value in (
            None, True, False, -1, 0, 299,
            86401, 900.0, "900"
        ):
            with self.subTest(value=value):
                cur = cursor_with_rows()

                with self.assertRaises(
                    APNsStaleAttemptRecoveryError
                ):
                    recover(
                        cur,
                        stale_after_seconds=value,
                    )

                cur.execute.assert_not_called()

    def test_invalid_batch_sizes_rejected(self):
        for value in (
            None, True, 0, -1, 101, 5.5, "5"
        ):
            with self.subTest(value=value):
                cur = cursor_with_rows()

                with self.assertRaises(
                    APNsStaleAttemptRecoveryError
                ):
                    recover(
                        cur,
                        batch_size=value,
                    )

                cur.execute.assert_not_called()

    def test_empty_recovery_is_safe(self):
        cur = cursor_with_rows([])
        self.assertEqual(recover(cur), [])
        cur.execute.assert_called_once()

    def test_returns_sorted_delivery_ids(self):
        cur = cursor_with_rows([
            (42,), (7,), (19,)
        ])

        self.assertEqual(
            recover(cur),
            [7, 19, 42],
        )

    def test_duplicate_result_ids_fail_closed(self):
        cur = cursor_with_rows([
            (42,), (42,)
        ])

        with self.assertRaises(
            APNsStaleAttemptRecoveryError
        ):
            recover(cur)

    def test_malformed_result_ids_fail_closed(self):
        for rows in (
            [(None,)],
            [(True,)],
            [("42",)],
            [(-42,)],
            [(42, 43)],
            [None],
            "invalid",
        ):
            with self.subTest(rows=rows):
                cur = cursor_with_rows()

                cur.fetchall.return_value = rows

                with self.assertRaises(
                    APNsStaleAttemptRecoveryError
                ):
                    recover(cur)

    def test_skips_locked_active_attempts(self):
        cur = cursor_with_rows()
        recover(cur)

        statement, _ = cur.execute.call_args.args

        self.assertIn(
            "FOR UPDATE SKIP LOCKED",
            statement,
        )

    def test_only_stale_attempting_rows_selected(self):
        cur = cursor_with_rows()
        recover(cur)

        statement, _ = cur.execute.call_args.args

        for marker in (
            "status = 'attempting'",
            "attempt_count = 1",
            "request_apns_id IS NOT NULL",
            "attempted_at IS NOT NULL",
            "statement_timestamp()",
        ):
            with self.subTest(marker=marker):
                self.assertIn(marker, statement)

    def test_recovery_never_sets_pending_or_retries(self):
        cur = cursor_with_rows()
        recover(cur)

        statement, _ = cur.execute.call_args.args

        self.assertIn(
            "status = 'uncertain'",
            statement,
        )
        self.assertIn(
            "provider_reason = 'AttemptStale'",
            statement,
        )
        self.assertNotIn(
            "status = 'pending'",
            statement,
        )
        self.assertNotIn(
            "SET attempt_count",
            statement,
        )

    def test_age_and_batch_are_parameterized(self):
        cur = cursor_with_rows()

        recover(
            cur,
            stale_after_seconds=1200,
            batch_size=17,
        )

        statement, parameters = cur.execute.call_args.args

        self.assertIn("LIMIT %s", statement)
        self.assertIn(
            "%s * INTERVAL '1 second'",
            statement,
        )
        self.assertEqual(
            parameters,
            (1200, 17),
        )

    def test_service_never_ends_transaction(self):
        cur = cursor_with_rows([(101,)])

        self.assertEqual(
            recover(cur),
            [101],
        )

        cur.connection.commit.assert_not_called()
        cur.connection.rollback.assert_not_called()
        cur.commit.assert_not_called()
        cur.rollback.assert_not_called()
        cur.close.assert_not_called()

    def test_database_errors_propagate(self):
        cur = cursor_with_rows()
        cur.execute.side_effect = RuntimeError(
            "synthetic database failure"
        )

        with self.assertRaises(RuntimeError):
            recover(cur)

    def test_no_sender_network_or_credentials(self):
        source = MODULE_FILE.read_text()

        for forbidden in (
            "import requests",
            "import httpx",
            "import socket",
            "urllib.request",
            "api.push.apple.com",
            "vault.reveal(",
            "device_token_ciphertext",
            "private_key",
            "send_notification(",
        ):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, source)


if __name__ == "__main__":
    unittest.main()
