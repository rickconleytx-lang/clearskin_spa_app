"""Offline tests: no PostgreSQL connection or provider calls."""
import os
import unittest
from unittest.mock import MagicMock, patch
from services import psp_master_admin_apns_worker_cli as cli

ENV = {
    "RENDER": "true",
    "PSP_APNS_API_ENVIRONMENT": "live",
    "PSP_APNS_ENVIRONMENT": "production",
    "PSP_APNS_LIVE_ENABLED": "1",
    "PSP_APNS_TRANSPORT_ENABLED": "1",
    "PSP_APNS_WORKER_ENABLED": "1",
    "PSP_APNS_WORKER_DB_HOST": "dpg-synthetic123-a",
    "PSP_APNS_WORKER_DB_PORT": "5432",
    "PSP_APNS_WORKER_DB_NAME": "clearskin_spa",
    "PSP_APNS_WORKER_DB_USER": "synthetic_login",
    "PSP_APNS_WORKER_DB_EXPECTED_ROLE": "synthetic_role",
    "PSP_APNS_WORKER_DB_PASSWORD": "synthetic-password",
}


class ProductionDatabaseTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(patch.stopall)
        patch.dict(os.environ, ENV, clear=True).start()
        self.conn = MagicMock()
        self.conn.autocommit = False
        self.conn.info.ssl_in_use = True
        self.cur = self.conn.cursor.return_value.__enter__.return_value
        self.cur.fetchone.return_value = (
            "clearskin_spa", "synthetic_login", "synthetic_role", "5432", True, False
        )
        self.connect = patch.object(cli, "_connect", return_value=self.conn).start()

    def test_connection_requires_tls_and_explicit_host(self):
        factory = cli.load_production_database_factory()
        self.connect.assert_not_called()
        self.assertIs(factory(), self.conn)
        settings = self.connect.call_args.kwargs
        self.assertEqual(settings["sslmode"], "require")
        self.assertEqual(settings["gssencmode"], "disable")
        self.assertEqual(settings["host"], ENV["PSP_APNS_WORKER_DB_HOST"])
        self.assertEqual(settings["passfile"], "/dev/null")
        self.assertEqual(settings["dbname"], "clearskin_spa")
        self.conn.commit.assert_called_once()

    def test_configuration_rejected_before_connection(self):
        for field, value in (
            ("RENDER", ""),
            ("PSP_APNS_LIVE_ENABLED", "0"),
            ("PSP_APNS_ENVIRONMENT", "development"),
            ("PSP_APNS_API_ENVIRONMENT", "local"),
            ("PSP_APNS_WORKER_DB_HOST", "127.0.0.1"),
            ("PSP_APNS_WORKER_DB_HOST", "/tmp/socket"),
            ("PSP_APNS_WORKER_DB_HOST", "dpg-a.example.com"),
            ("PSP_APNS_WORKER_DB_HOST", "dpg-a,dpg-b"),
            ("PSP_APNS_WORKER_DB_PORT", "55432"),
            ("PSP_APNS_WORKER_DB_NAME", "postgres"),
            ("PSP_APNS_WORKER_DB_USER", ""),
            ("PSP_APNS_WORKER_DB_EXPECTED_ROLE", ""),
            ("PSP_APNS_WORKER_DB_EXPECTED_ROLE", "invalid role"),
            ("PSP_APNS_WORKER_DB_EXPECTED_ROLE", "role;invalid"),
            ("PSP_APNS_WORKER_DB_PASSWORD", ""),
            ("PSP_APNS_WORKER_DB_DATA_DIRECTORY", "/tmp/data"),
            ("PGHOSTADDR", "192.0.2.1"),
        ):
            with self.subTest(field=field, value=value):
                with patch.dict(os.environ, {field: value}):
                    with self.assertRaises(cli.APNsWorkerCLIError):
                        cli.load_production_database_factory()
        self.connect.assert_not_called()

    def test_rejects_wrong_database_identity_or_replica(self):
        for row in (
            ("other", "synthetic_login", "synthetic_role", "5432", True, False),
            ("clearskin_spa", "other", "synthetic_role", "5432", True, False),
            ("clearskin_spa", "synthetic_login", "other", "5432", True, False),
            ("clearskin_spa", "synthetic_login", "synthetic_role", "55432", True, False),
            ("clearskin_spa", "synthetic_login", "synthetic_role", "5432", False, False),
            ("clearskin_spa", "synthetic_login", "synthetic_role", "5432", True, True),
        ):
            with self.subTest(row=row):
                self.conn.reset_mock()
                self.cur.fetchone.return_value = row
                with self.assertRaises(cli.APNsWorkerCLIError):
                    cli.load_production_database_factory()()
                self.conn.rollback.assert_called_once()
                self.conn.close.assert_called_once()
                self.conn.commit.assert_not_called()

    def test_login_and_effective_role_checked_independently(self):
        self.assertIs(
            cli.load_production_database_factory()(),
            self.conn,
        )

        self.assertEqual(
            self.connect.call_args.kwargs["user"],
            "synthetic_login",
        )

        identity_query = self.cur.execute.call_args_list[0].args[0]

        self.assertIn("session_user, current_user", identity_query)

    def test_missing_expected_role_fails_closed(self):
        os.environ.pop("PSP_APNS_WORKER_DB_EXPECTED_ROLE")

        with self.assertRaises(cli.APNsWorkerCLIError):
            cli.load_production_database_factory()

        self.connect.assert_not_called()

    def test_matching_login_and_effective_role_allowed(self):
        with patch.dict(os.environ, {
            "PSP_APNS_WORKER_DB_EXPECTED_ROLE": "synthetic_login",
        }):
            self.cur.fetchone.return_value = (
                "clearskin_spa",
                "synthetic_login",
                "synthetic_login",
                "5432",
                True,
                False,
            )

            self.assertIs(
                cli.load_production_database_factory()(),
                self.conn,
            )

    def test_rejects_plaintext(self):
        self.conn.info.ssl_in_use = False
        with self.assertRaises(cli.APNsWorkerCLIError):
            cli.load_production_database_factory()()
        self.conn.close.assert_called_once()
        self.conn.cursor.assert_not_called()

    def test_scope_checked_again_before_connection(self):
        factory = cli.load_production_database_factory()
        with patch.dict(os.environ, {"PSP_APNS_LIVE_ENABLED": "0"}):
            with self.assertRaises(cli.APNsWorkerCLIError):
                factory()
        self.connect.assert_not_called()

    def test_cli_uses_production_factory_only_when_executing(self):
        with patch.object(cli, "load_production_database_factory") as live, \
             patch.object(cli, "load_database_factory") as local, \
             patch.object(cli, "run_apns_delivery_batch", return_value={"status": "complete"}) as run, \
             patch("builtins.print"):
            self.assertEqual(cli.main([]), 0)
            live.assert_not_called()
            run.assert_not_called()
            self.assertEqual(cli.main(["--execute"]), 0)
            live.assert_called_once()
            local.assert_not_called()
            run.assert_called_once_with(connection_factory=live.return_value, batch_size=1)
        self.connect.assert_not_called()

    def test_connection_error_redacted(self):
        self.connect.side_effect = RuntimeError("synthetic-password")
        with self.assertRaisesRegex(cli.APNsWorkerCLIError, "^Protected Production database unavailable$"):
            cli.load_production_database_factory()()

    def test_default_database_url_is_not_used(self):
        with patch.dict(os.environ, {"DATABASE_URL": "postgresql://ignored.invalid/db", "PSP_APNS_WORKER_DB_HOST": ""}):
            with self.assertRaises(cli.APNsWorkerCLIError):
                cli.load_production_database_factory()
        self.connect.assert_not_called()


if __name__ == "__main__":
    unittest.main()
