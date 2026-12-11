"""Standalone Client import admission regression tests."""

import importlib.util
import unittest

from pathlib import Path
from unittest.mock import MagicMock


ROOT = Path(__file__).resolve().parents[1]

SPEC = importlib.util.spec_from_file_location(
    "_psp_client_import_admission_tests",
    ROOT / "services/client_import_admission.py",
)

admission = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(admission)


class ClientImportAdmissionTests(unittest.TestCase):

    def setUp(self):
        self.conn = MagicMock()
        self.conn.closed = 0
        self.conn.autocommit = False

        self.cur = self.conn.cursor.return_value
        self.cur.closed = False
        self.cur.connection = self.conn
        self.cur.fetchone.return_value = (True,)

    def tearDown(self):
        # Transaction and connection lifecycle always
        # belong to the import creation caller.
        self.conn.commit.assert_not_called()
        self.conn.rollback.assert_not_called()
        self.conn.close.assert_not_called()
        self.cur.close.assert_not_called()

    def acquire(self):
        return admission.acquire_client_import_reservation(
            self.conn,
            self.cur,
        )

    def assert_unavailable(self):
        with self.assertRaises(
            admission.ClientImportAdmissionError
        ) as raised:
            self.acquire()

        self.assertIs(
            type(raised.exception),
            admission.ClientImportAdmissionError,
        )

        self.assertEqual(
            str(raised.exception),
            admission.CLIENT_IMPORT_UNAVAILABLE_MESSAGE,
        )

    def test_transaction_reservation_acquired(self):
        self.assertIsNone(self.acquire())

        self.cur.execute.assert_called_once()
        self.cur.fetchone.assert_called_once_with()

        args, kwargs = self.cur.execute.call_args
        statement, parameters = args

        normalized = " ".join(
            statement.rsplit(";", 1)[-1].split()
        )

        self.assertEqual(
            normalized,
            "SELECT pg_try_advisory_xact_lock( "
            "%s::integer, %s::integer )",
        )

        self.assertEqual(
            parameters,
            (-1347637331, 1129074254),
        )

        self.assertEqual(kwargs, {})

    def test_busy_reservation_rejected(self):
        self.cur.fetchone.return_value = (False,)

        with self.assertRaises(
            admission.ClientImportBusyError
        ) as raised:
            self.acquire()

        self.assertEqual(
            str(raised.exception),
            admission.CLIENT_IMPORT_BUSY_MESSAGE,
        )

        self.cur.execute.assert_called_once()

    def test_autocommit_rejected_before_query(self):
        self.conn.autocommit = True
        self.assert_unavailable()
        self.cur.execute.assert_not_called()

    def test_closed_connection_rejected(self):
        self.conn.closed = 1
        self.assert_unavailable()
        self.cur.execute.assert_not_called()

    def test_closed_cursor_rejected(self):
        self.cur.closed = True
        self.assert_unavailable()
        self.cur.execute.assert_not_called()

    def test_different_cursor_connection_rejected(self):
        self.cur.connection = MagicMock()
        self.assert_unavailable()
        self.cur.execute.assert_not_called()

    def test_invalid_database_responses_rejected(self):
        for result in (
            None,
            (),
            (None,),
            (1,),
            ("true",),
            (True, False),
            [True],
        ):
            with self.subTest(result=result):
                self.cur.fetchone.return_value = result
                self.assert_unavailable()

    def test_query_failure_has_safe_error(self):
        self.cur.execute.side_effect = RuntimeError(
            "SYNTHETIC_PRIVATE_DATABASE_ERROR"
        )

        self.assert_unavailable()
        self.cur.fetchone.assert_not_called()

    def test_fetch_failure_has_safe_error(self):
        self.cur.fetchone.side_effect = RuntimeError(
            "SYNTHETIC_PRIVATE_DATABASE_ERROR"
        )

        self.assert_unavailable()


    def test_timeout_policy_precedes_reservation(self):
        self.acquire()

        statement, parameters = self.cur.execute.call_args.args

        parts = [
            " ".join(part.split())
            for part in statement.split(";")
            if part.strip()
        ]

        self.assertEqual(len(parts), 2)

        policy, reservation = parts

        self.assertTrue(
            policy.startswith("SELECT set_config(")
        )

        self.assertIn(
            "('lock_timeout', 5000)",
            policy,
        )

        self.assertIn(
            "('statement_timeout', 30000)",
            policy,
        )

        self.assertIn(
            "('idle_in_transaction_session_timeout', 90000)",
            policy,
        )

        self.assertIn(
            "('transaction_timeout', 120000)",
            policy,
        )

        self.assertIn(
            "NULLIF(settings.setting::integer, 0)",
            policy,
        )

        self.assertIn("LEAST(", policy)

        self.assertIn(
            "::text || 'ms', true",
            policy,
        )

        self.assertIn(
            "settings.unit = 'ms'",
            policy,
        )

        self.assertEqual(
            reservation,
            "SELECT pg_try_advisory_xact_lock( "
            "%s::integer, %s::integer )",
        )

        self.assertEqual(
            parameters,
            (-1347637331, 1129074254),
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
