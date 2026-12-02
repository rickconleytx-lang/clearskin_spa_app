"""Offline tests for the controlled APNs worker CLI."""

import io
import os
import unittest

from contextlib import redirect_stdout, redirect_stderr
from unittest.mock import MagicMock, patch

from services import (
    psp_master_admin_apns_worker_cli as cli,
)


ENVIRONMENT = {
    "PSP_APNS_API_ENVIRONMENT": "local",
    "PSP_APNS_ENVIRONMENT": "development",
    "PSP_APNS_TRANSPORT_ENABLED": "1",
    "PSP_APNS_WORKER_ENABLED": "1",
    "PSP_APNS_WORKER_DB_HOST": "/private/tmp/synthetic/socket",
    "PSP_APNS_WORKER_DB_PORT": "55432",
    "PSP_APNS_WORKER_DB_NAME": "synthetic_psp",
    "PSP_APNS_WORKER_DB_USER": "synthetic_admin",
    "PSP_APNS_WORKER_DB_DATA_DIRECTORY":
        "/private/tmp/synthetic/data",
    "PSP_APNS_WORKER_DB_PASSWORD":
        "synthetic-private-password",
}


class WorkerCLITests(unittest.TestCase):

    def setUp(self):
        environment = patch.dict(
            os.environ,
            ENVIRONMENT,
            clear=True,
        )

        environment.start()
        self.addCleanup(environment.stop)

        self.conn = MagicMock()
        self.conn.autocommit = False

        self.cur = (
            self.conn.cursor.return_value
            .__enter__.return_value
        )

        self.expected = (
            "synthetic_psp",
            "synthetic_admin",
            "/private/tmp/synthetic/data",
            "55432",
            None,
        )

        self.cur.fetchone.return_value = self.expected

        connector = patch.object(
            cli,
            "_connect",
            return_value=self.conn,
        )

        self.connect = connector.start()
        self.addCleanup(connector.stop)

        runner = patch.object(
            cli,
            "run_apns_delivery_batch",
            return_value={
                "status": "complete",
                "processed": 1,
            },
        )

        self.run = runner.start()
        self.addCleanup(runner.stop)

    def invoke(self, args):
        output = io.StringIO()
        errors = io.StringIO()

        with redirect_stdout(output):
            with redirect_stderr(errors):
                code = cli.main(args)

        return code, output.getvalue(), errors.getvalue()

    def test_default_invocation_never_executes(self):
        with patch.object(
            cli,
            "load_database_factory",
        ) as factory:

            code, output, errors = self.invoke([])

        self.assertEqual(code, 0)
        self.assertIn("not_executed", output)
        self.assertIn('"batch_size": 1', output)
        self.assertEqual(errors, "")

        factory.assert_not_called()
        self.run.assert_not_called()
        self.connect.assert_not_called()

    def test_execute_requires_enabled_sandbox_worker(self):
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
                    code, _, errors = self.invoke(
                        ["--execute"]
                    )

                    self.assertEqual(code, 2)
                    self.assertIn("disabled", errors)

        self.run.assert_not_called()
        self.connect.assert_not_called()

    def test_default_execution_batch_is_one(self):
        code, _, _ = self.invoke(["--execute"])

        self.assertEqual(code, 0)

        self.assertEqual(
            self.run.call_args.kwargs["batch_size"],
            1,
        )

        self.assertTrue(
            callable(
                self.run.call_args.kwargs[
                    "connection_factory"
                ]
            )
        )

    def test_explicit_batch_limit_forwarded(self):
        code, _, _ = self.invoke(
            ["--execute", "--batch-size", "20"]
        )

        self.assertEqual(code, 0)

        self.assertEqual(
            self.run.call_args.kwargs["batch_size"],
            20,
        )

    def test_invalid_batch_size_rejected(self):
        for value in ("0", "-1", "21", "abc"):
            with self.subTest(value=value):

                with redirect_stderr(io.StringIO()):
                    with self.assertRaises(SystemExit):
                        cli.main([
                            "--execute",
                            "--batch-size",
                            value,
                        ])

        self.run.assert_not_called()

    def test_remote_and_implicit_database_hosts_rejected(self):
        for host in (
            "",
            "localhost",
            "192.0.2.1",
            "database.example.com",
            "127.0.0.1,192.0.2.1",
        ):
            with self.subTest(host=host):
                with patch.dict(
                    os.environ,
                    {"PSP_APNS_WORKER_DB_HOST": host},
                ):
                    with self.assertRaises(
                        cli.APNsWorkerCLIError
                    ):
                        cli.load_database_factory()

        self.connect.assert_not_called()

    def test_implicit_libpq_overrides_rejected(self):
        for field in (
            "PGHOSTADDR",
            "PGSERVICE",
            "PGOPTIONS",
            "PGDATABASE",
        ):
            with self.subTest(field=field):
                with patch.dict(
                    os.environ,
                    {field: "synthetic-override"},
                ):
                    with self.assertRaises(
                        cli.APNsWorkerCLIError
                    ):
                        cli.load_database_factory()

        self.connect.assert_not_called()

    def test_database_url_cannot_replace_explicit_configuration(self):
        with patch.dict(
            os.environ,
            {
                "DATABASE_URL":
                    "postgresql://synthetic.invalid/db",
                "PSP_APNS_WORKER_DB_NAME": "",
            },
        ):
            code, _, errors = self.invoke(
                ["--execute"]
            )

        self.assertEqual(code, 2)
        self.assertNotIn("synthetic.invalid", errors)

        self.run.assert_not_called()
        self.connect.assert_not_called()

    def test_local_database_identity_verified_before_return(self):
        factory = cli.load_database_factory()

        self.assertIs(factory(), self.conn)

        self.assertEqual(
            self.connect.call_args.kwargs["host"],
            ENVIRONMENT["PSP_APNS_WORKER_DB_HOST"],
        )

        self.assertEqual(
            self.connect.call_args.kwargs["passfile"],
            "/dev/null",
        )

        self.assertEqual(
            self.cur.execute.call_count, 4
        )

        self.conn.commit.assert_called_once()
        self.conn.close.assert_not_called()

    def test_loopback_requires_matching_server_address(self):
        with patch.dict(
            os.environ,
            {"PSP_APNS_WORKER_DB_HOST": "127.0.0.1"},
        ):
            self.cur.fetchone.return_value = (
                *self.expected[:-1], "127.0.0.1"
            )

            factory = cli.load_database_factory()

            self.assertIs(factory(), self.conn)

        self.assertEqual(
            self.connect.call_args.kwargs["hostaddr"],
            "127.0.0.1",
        )

    def test_each_database_identity_mismatch_closes_connection(self):
        for index, value in (
            (0, "wrong_database"),
            (1, "wrong_user"),
            (2, "/wrong/data"),
            (3, "5432"),
            (4, "192.0.2.1"),
        ):
            with self.subTest(index=index):

                self.conn.reset_mock()

                identity = list(self.expected)
                identity[index] = value

                self.cur.fetchone.return_value = (
                    tuple(identity)
                )

                factory = cli.load_database_factory()

                with self.assertRaisesRegex(
                    cli.APNsWorkerCLIError,
                    "^Protected local database unavailable$",
                ):
                    factory()

                self.conn.rollback.assert_called_once()
                self.conn.close.assert_called_once()
                self.conn.commit.assert_not_called()

    def test_connection_failure_does_not_expose_credentials(self):
        self.connect.side_effect = RuntimeError(
            "synthetic-private-password"
        )

        factory = cli.load_database_factory()

        with self.assertRaisesRegex(
            cli.APNsWorkerCLIError,
            "^Protected local database unavailable$",
        ):
            factory()

    def test_stopped_worker_returns_distinct_exit_status(self):
        self.run.return_value = {
            "status": "stopped",
            "processed": 1,
            "stop_reason": "rejected",
        }

        code, output, _ = self.invoke(["--execute"])

        self.assertEqual(code, 3)
        self.assertIn("rejected", output)

        self.run.assert_called_once()

    def test_worker_failure_is_sanitized(self):
        self.run.side_effect = RuntimeError(
            "synthetic-private-provider-key"
        )

        code, output, errors = self.invoke(
            ["--execute"]
        )

        self.assertEqual(code, 2)
        self.assertEqual(output, "")

        self.assertNotIn(
            "synthetic-private-provider-key",
            errors,
        )

        self.run.assert_called_once()




class TargetedWorkerCLITests(unittest.TestCase):

    ARGS = [
        "--test-delivery-id", "55",
        "--test-notification-id", "123",
        "--test-owner-id", "42",
        "--test-device-id", "77",
    ]

    def setUp(self):
        environment = patch.dict(
            os.environ,
            {
                "PSP_APNS_API_ENVIRONMENT": "local",
                "PSP_APNS_ENVIRONMENT": "development",
                "PSP_APNS_LIVE_ENABLED": "0",
                "PSP_APNS_TEST_ENABLED": "1",
                "PSP_APNS_TRANSPORT_ENABLED": "1",
                "PSP_APNS_ENQUEUE_ENABLED": "0",
                "PSP_APNS_WORKER_ENABLED": "0",
            },
            clear=True,
        )

        environment.start()
        self.addCleanup(environment.stop)

        self.provider = MagicMock()
        self.provider.__enter__.return_value = self.provider

        self.local = self.start_patch(
            "load_database_factory",
            return_value=MagicMock(),
        )

        self.live = self.start_patch(
            "load_production_database_factory",
            return_value=MagicMock(),
        )

        self.loader = self.start_patch(
            "load_apns_provider_context",
            return_value=self.provider,
        )

        self.submit = self.start_patch(
            "submit_apns_delivery",
            return_value={
                "status": "accepted",
                "submitted": True,
            },
        )

        self.batch = self.start_patch(
            "run_apns_delivery_batch",
            side_effect=AssertionError(
                "General batch execution prohibited"
            ),
        )

        self.connector = self.start_patch(
            "_connect",
            side_effect=AssertionError(
                "Actual database connection prohibited"
            ),
        )

    def start_patch(self, name, **kwargs):
        patcher = patch.object(cli, name, **kwargs)

        result = patcher.start()
        self.addCleanup(patcher.stop)

        return result

    def invoke(self, args):
        output = io.StringIO()
        errors = io.StringIO()

        with redirect_stdout(output), redirect_stderr(errors):
            code = cli.main(args)

        return code, output.getvalue(), errors.getvalue()

    def execute(self):
        return self.invoke([
            "--execute", *self.ARGS
        ])

    def assert_no_operations(self):
        self.local.assert_not_called()
        self.live.assert_not_called()
        self.loader.assert_not_called()
        self.submit.assert_not_called()
        self.batch.assert_not_called()
        self.connector.assert_not_called()

    def test_targeted_dry_run_never_loads_provider_or_database(self):
        code, output, errors = self.invoke(self.ARGS)

        self.assertEqual(code, 0)
        self.assertIn("not_executed", output)
        self.assertIn("targeted_test", output)
        self.assertEqual(errors, "")

        self.assert_no_operations()

    def test_targeted_partial_and_mixed_arguments_rejected(self):
        invalid_arguments = [
            ["--test-delivery-id", "55"],
            self.ARGS[:-2],
            [*self.ARGS, "--batch-size", "1"],
        ]

        for arguments in invalid_arguments:
            with self.subTest(arguments=arguments):
                with self.assertRaises(SystemExit) as error:
                    self.invoke(["--execute", *arguments])

                self.assertEqual(error.exception.code, 2)

        self.assert_no_operations()

    def test_targeted_invalid_identifiers_rejected(self):
        for index, value in (
            (1, "0"),
            (1, "-1"),
            (1, "9223372036854775808"),
            (3, "invalid"),
            (5, "2147483648"),
            (7, "0"),
        ):
            arguments = list(self.ARGS)
            arguments[index] = value

            with self.subTest(index=index, value=value):
                with self.assertRaises(SystemExit):
                    self.invoke(["--execute", *arguments])

        self.assert_no_operations()

    def test_targeted_activation_requires_all_controls(self):
        for name, value in (
            ("PSP_APNS_TEST_ENABLED", "0"),
            ("PSP_APNS_TRANSPORT_ENABLED", "0"),
            ("PSP_APNS_ENQUEUE_ENABLED", "1"),
            ("PSP_APNS_ENQUEUE_ENABLED", ""),
            ("PSP_APNS_WORKER_ENABLED", "1"),
            ("PSP_APNS_WORKER_ENABLED", ""),
            ("PSP_APNS_API_ENVIRONMENT", ""),
        ):
            with self.subTest(name=name, value=value):
                with patch.dict(os.environ, {name: value}):
                    code, _, errors = self.execute()

                    self.assertEqual(code, 2)
                    self.assertIn("disabled", errors)

        self.assert_no_operations()

    def test_targeted_local_submission_uses_exact_identifiers(self):
        code, output, errors = self.execute()

        self.assertEqual(code, 0)
        self.assertIn("accepted", output)
        self.assertEqual(errors, "")

        self.local.assert_called_once_with()
        self.live.assert_not_called()
        self.loader.assert_called_once_with()

        self.submit.assert_called_once_with(
            connection_factory=self.local.return_value,
            provider=self.provider,
            delivery_id=55,
            test_target=(42, 123, 77),
        )

        self.provider.__enter__.assert_called_once()
        self.provider.__exit__.assert_called_once()
        self.batch.assert_not_called()
        self.connector.assert_not_called()

    def test_targeted_production_requires_master_gate(self):
        with patch.dict(
            os.environ,
            {
                "PSP_APNS_API_ENVIRONMENT": "live",
                "PSP_APNS_ENVIRONMENT": "production",
                "PSP_APNS_LIVE_ENABLED": "0",
                "RENDER": "true",
            },
        ):
            code, _, _ = self.execute()
            self.assertEqual(code, 2)

            self.assert_no_operations()

            with patch.dict(
                os.environ,
                {"PSP_APNS_LIVE_ENABLED": "1"},
            ):
                code, output, _ = self.execute()

                self.assertEqual(code, 0)
                self.assertIn("accepted", output)

        self.live.assert_called_once_with()
        self.local.assert_not_called()

        self.submit.assert_called_once_with(
            connection_factory=self.live.return_value,
            provider=self.provider,
            delivery_id=55,
            test_target=(42, 123, 77),
        )

        self.batch.assert_not_called()
        self.connector.assert_not_called()

    def test_targeted_missing_provider_never_submits(self):
        self.loader.return_value = None

        code, output, errors = self.execute()

        self.assertEqual(code, 2)
        self.assertEqual(output, "")
        self.assertIn("failed", errors)

        self.submit.assert_not_called()
        self.batch.assert_not_called()
        self.connector.assert_not_called()

    def test_targeted_gate_withdrawal_after_provider_load(self):
        def load():
            os.environ["PSP_APNS_WORKER_ENABLED"] = "1"
            return self.provider

        self.loader.side_effect = load

        code, _, _ = self.execute()

        self.assertEqual(code, 2)

        self.provider.__exit__.assert_called_once()
        self.submit.assert_not_called()
        self.batch.assert_not_called()

    def test_targeted_outcomes_use_controlled_exit_statuses(self):
        for status, submitted, expected_code in (
            ("accepted", True, 0),
            ("rejected", True, 3),
            ("uncertain", False, 3),
            ("uncertain", True, 3),
            ("skipped", False, 2),
            ("disabled", False, 2),
            ("not_found", False, 2),
            ("not_pending", False, 2),
        ):
            with self.subTest(
                status=status,
                submitted=submitted,
            ):
                self.submit.return_value = {
                    "status": status,
                    "submitted": submitted,
                }

                code, output, errors = self.execute()

                self.assertEqual(code, expected_code)
                self.assertIn(status, output)
                self.assertEqual(errors, "")

        self.batch.assert_not_called()
        self.connector.assert_not_called()

    def test_targeted_invalid_results_and_exceptions_sanitized(self):
        for result in (
            None,
            {},
            {"status": "synthetic-secret", "submitted": True},
            {"status": "accepted", "submitted": False},
            {"status": "skipped", "submitted": True},
            {"status": "accepted", "submitted": 1},
        ):
            with self.subTest(result=result):
                self.submit.return_value = result

                code, output, errors = self.execute()

                self.assertEqual(code, 2)
                self.assertEqual(output, "")
                self.assertNotIn("synthetic-secret", errors)

        self.submit.side_effect = RuntimeError(
            "synthetic-private-provider-key"
        )

        code, output, errors = self.execute()

        self.assertEqual(code, 2)
        self.assertEqual(output, "")
        self.assertNotIn(
            "synthetic-private-provider-key", errors
        )

        self.batch.assert_not_called()
        self.connector.assert_not_called()



if __name__ == "__main__":
    unittest.main()
