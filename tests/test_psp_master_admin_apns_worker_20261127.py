"""Offline controlled APNs worker regression tests."""

import os
import unittest

from unittest.mock import MagicMock, patch

from services import (
    psp_master_admin_apns_worker as worker,
)


class APNsWorkerTests(unittest.TestCase):

    def setUp(self):
        environment = patch.dict(
            os.environ,
            {
                "PSP_APNS_API_ENVIRONMENT": "local",
                "PSP_APNS_ENVIRONMENT": "development",
                "PSP_APNS_TRANSPORT_ENABLED": "1",
                "PSP_APNS_WORKER_ENABLED": "1",
            },
            clear=True,
        )

        environment.start()
        self.addCleanup(environment.stop)

        self.factory = MagicMock()
        self.provider = MagicMock()

        self.load = self.start_patch(
            "load_apns_provider_context",
            return_value=self.provider,
        )

        self.prepare = self.start_patch(
            "_prepare_batch",
            return_value=([91], [101, 102, 103]),
        )

        self.submit = self.start_patch(
            "submit_apns_delivery",
            return_value={
                "status": "accepted",
                "submitted": True,
            },
        )

    def start_patch(self, name, **kwargs):
        patcher = patch.object(
            worker, name, **kwargs
        )

        result = patcher.start()
        self.addCleanup(patcher.stop)

        return result

    def run_batch(self, batch_size=20):
        return worker.run_apns_delivery_batch(
            connection_factory=self.factory,
            batch_size=batch_size,
        )

    def test_disabled_worker_never_loads_credentials_or_database(self):
        for field, value in (
            ("PSP_APNS_WORKER_ENABLED", "0"),
            ("PSP_APNS_TRANSPORT_ENABLED", "0"),
            ("PSP_APNS_API_ENVIRONMENT", "live"),
            ("PSP_APNS_ENVIRONMENT", "production"),
        ):
            with self.subTest(field=field):
                with patch.dict(
                    os.environ,
                    {field: value},
                ):
                    result = self.run_batch()

                    self.assertEqual(
                        result["status"], "disabled"
                    )

        self.load.assert_not_called()
        self.prepare.assert_not_called()
        self.factory.assert_not_called()
        self.submit.assert_not_called()

    def test_invalid_batch_limits_rejected(self):
        for value in (0, -1, 21, True, "20", None):
            with self.subTest(value=value):
                with self.assertRaises(
                    worker.APNsWorkerError
                ):
                    self.run_batch(value)

        self.load.assert_not_called()
        self.submit.assert_not_called()

    def test_provider_context_loaded_once_and_reused(self):
        result = self.run_batch()

        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["reconciled"], 1)
        self.assertEqual(result["selected"], 3)
        self.assertEqual(result["processed"], 3)
        self.assertEqual(result["outcomes"]["accepted"], 3)

        self.load.assert_called_once()
        self.provider.__enter__.assert_called_once()
        self.provider.__exit__.assert_called_once()

        self.assertEqual(
            [
                call.kwargs["delivery_id"]
                for call in self.submit.call_args_list
            ],
            [101, 102, 103],
        )

        self.assertTrue(
            all(
                call.kwargs["provider"] is self.provider
                for call in self.submit.call_args_list
            )
        )

    def test_no_provider_configuration_means_no_work(self):
        self.load.return_value = None

        self.assertEqual(
            self.run_batch()["status"], "disabled"
        )

        self.prepare.assert_not_called()
        self.submit.assert_not_called()

    def test_empty_batch_performs_no_submission(self):
        self.prepare.return_value = ([], [])

        result = self.run_batch()

        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["selected"], 0)
        self.assertEqual(result["processed"], 0)

        self.submit.assert_not_called()

    def test_rejected_or_uncertain_outcome_stops_batch(self):
        for state in ("rejected", "uncertain"):
            with self.subTest(state=state):

                self.submit.reset_mock()

                self.submit.return_value = {
                    "status": state,
                    "submitted": True,
                }

                result = self.run_batch()

                self.assertEqual(
                    result["status"], "stopped"
                )

                self.assertEqual(
                    result["stop_reason"], state
                )

                self.assertEqual(
                    result["outcomes"][state], 1
                )

                self.submit.assert_called_once()

    def test_skipped_or_already_processed_delivery_allows_next(self):
        self.submit.side_effect = [
            {"status": "skipped", "submitted": False},
            {"status": "not_pending", "submitted": False},
            {"status": "accepted", "submitted": True},
        ]

        result = self.run_batch()

        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["processed"], 3)
        self.assertEqual(result["outcomes"]["skipped"], 1)
        self.assertEqual(result["outcomes"]["not_pending"], 1)
        self.assertEqual(result["outcomes"]["accepted"], 1)

    def test_unexpected_submission_error_stops_without_retry(self):
        self.submit.side_effect = RuntimeError(
            "synthetic-sensitive-error"
        )

        result = self.run_batch()

        self.assertEqual(result["status"], "stopped")
        self.assertEqual(
            result["stop_reason"],
            "submission_failed",
        )

        self.assertNotIn(
            "synthetic-sensitive-error",
            repr(result),
        )

        self.submit.assert_called_once()
        self.provider.__exit__.assert_called_once()

    def test_worker_disabled_between_deliveries(self):
        def first(**kwargs):
            os.environ["PSP_APNS_WORKER_ENABLED"] = "0"

            return {
                "status": "accepted",
                "submitted": True,
            }

        self.submit.side_effect = first

        result = self.run_batch()

        self.assertEqual(result["status"], "stopped")

        self.assertEqual(
            result["stop_reason"],
            "worker_disabled",
        )

        self.assertEqual(result["processed"], 1)
        self.submit.assert_called_once()

    def test_invalid_outcomes_stop_without_processing_more(self):
        for value in (
            None,
            {"status": "unknown", "submitted": True},
            {"status": "accepted", "submitted": False},
            {"status": "skipped", "submitted": True},
        ):
            with self.subTest(value=value):

                self.submit.reset_mock()
                self.submit.return_value = value

                result = self.run_batch()

                self.assertEqual(
                    result["stop_reason"],
                    "invalid_outcome",
                )

                self.submit.assert_called_once()

    def test_preparation_failure_closes_provider_without_submission(self):
        self.prepare.side_effect = RuntimeError(
            "synthetic-private-database-error"
        )

        with self.assertRaisesRegex(
            worker.APNsWorkerError,
            "^Controlled APNs batch failed$",
        ):
            self.run_batch()

        self.submit.assert_not_called()
        self.provider.__exit__.assert_called_once()


class WorkerDatabaseContractTests(unittest.TestCase):

    def setUp(self):
        environment = patch.dict(os.environ, {
            "PSP_APNS_API_ENVIRONMENT": "local",
            "PSP_APNS_ENVIRONMENT": "development",
        }, clear=True)
        environment.start()
        self.addCleanup(environment.stop)

    def test_recovery_is_sandbox_scoped_and_never_requeues(self):
        cur = MagicMock()
        cur.fetchall.return_value = [(91,)]

        self.assertEqual(
            worker._recover_scoped_attempts(cur, 20, ("local", "development")),
            [91],
        )

        sql, params = cur.execute.call_args.args
        sql = " ".join(sql.split())

        self.assertIn("d.api_environment = %s", sql)
        self.assertIn("d.apns_environment = %s", sql)
        self.assertIn("FOR UPDATE OF l SKIP LOCKED", sql)
        self.assertIn("SET status = 'uncertain'", sql)
        self.assertNotIn("SET status = 'pending'", sql)

        self.assertEqual(
            params,
            (900, "local", "development", worker.BUNDLE_IDENTIFIER, 20),
        )

    def test_pending_selection_is_bounded_and_owner_scoped(self):
        cur = MagicMock()
        cur.fetchall.return_value = [(101,), (102,)]

        self.assertEqual(
            worker._select_pending(cur, 2, ("local", "development")),
            [101, 102],
        )

        sql, params = cur.execute.call_args.args
        sql = " ".join(sql.split())

        self.assertIn("l.status = 'pending'", sql)
        self.assertIn("l.attempt_count = 0", sql)
        self.assertIn("d.api_environment = %s", sql)
        self.assertIn("d.apns_environment = %s", sql)

        self.assertIn(
            "e.master_admin_user_id = d.master_admin_user_id",
            sql,
        )

        self.assertIn("<> '_test'", sql)
        self.assertIn("LIMIT %s", sql)
        self.assertNotIn("FOR UPDATE", sql)

        self.assertEqual(
            params,
            ("local", "development", worker.BUNDLE_IDENTIFIER, False, 300, 2),
        )

    def test_malformed_or_duplicate_selection_fails_closed(self):
        for rows in (
            [(1,), (1,)],
            [(True,)],
            [(0,)],
            [(-1,)],
            [(1, 2)],
            [(1,), (2,), (3,)],
        ):
            with self.subTest(rows=rows):
                with self.assertRaises(
                    worker.APNsWorkerError
                ):
                    worker._validate_ids(rows, 2)

    def test_preparation_commits_and_closes_before_returning(self):
        conn = MagicMock()
        conn.autocommit = False

        cur = (
            conn.cursor.return_value
            .__enter__.return_value
        )

        cur.fetchall.side_effect = [
            [(91,)],
            [(101,), (102,)],
        ]

        result = worker._prepare_batch(
            lambda: conn, 20
        )

        self.assertEqual(result, ([91], [101, 102]))
        conn.commit.assert_called_once()
        conn.close.assert_called_once()

    def test_preparation_failure_rolls_back_and_closes(self):
        conn = MagicMock()
        conn.autocommit = False

        cur = (
            conn.cursor.return_value
            .__enter__.return_value
        )

        cur.fetchall.side_effect = [
            [(91,)],
            RuntimeError("synthetic-query-error"),
        ]

        with self.assertRaises(RuntimeError):
            worker._prepare_batch(
                lambda: conn, 20
            )

        conn.commit.assert_not_called()
        conn.rollback.assert_called_once()
        conn.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
