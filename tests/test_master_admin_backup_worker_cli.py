import json
import tempfile
import unittest

from pathlib import Path
from unittest.mock import patch

from services.master_admin_backup_worker import (
    WorkerError,
)

from services.master_admin_backup_worker_cli import (
    load_config,
    execute_once,
)


MODULE = "services.master_admin_backup_worker_cli"


class BackupWorkerCLITest(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(
            prefix="psp-backup-cli-test."
        )

        self.addCleanup(self.temp.cleanup)

        self.directory = Path(self.temp.name)

        self.directory.chmod(0o700)

        self.path = (
            self.directory / "worker.json"
        )

        self.data = {
            "origin": "https://example.invalid",
            "hmac_key": "ab" * 32,
            "enabled": False,
        }

        self.write_config()

    def write_config(self):
        self.path.write_text(
            json.dumps(self.data),
            encoding="utf-8",
        )

        self.path.chmod(0o600)

    def test_disabled_worker_no_execution(self):
        config = load_config(self.path)

        self.assertFalse(config["enabled"])

        with (
            patch(f"{MODULE}.BackupWorker") as worker,
            patch(f"{MODULE}.WorkerState") as state,
            patch(f"{MODULE}.ManualBackupRunner") as runner,
        ):
            result = execute_once(
                config,
                self.directory,
            )

            self.assertEqual(result, "disabled")

            worker.assert_not_called()
            state.assert_not_called()
            runner.assert_not_called()

    def test_configuration_security(self):
        self.path.chmod(0o644)

        with self.assertRaises(WorkerError):
            load_config(self.path)

        self.path.chmod(0o600)

        self.data["origin"] = (
            "http://example.invalid"
        )

        self.write_config()

        with self.assertRaises(WorkerError):
            load_config(self.path)

        self.data["origin"] = (
            "https://example.invalid"
        )

        self.data["hmac_key"] = "invalid"

        self.write_config()

        with self.assertRaises(WorkerError):
            load_config(self.path)

    def test_enabled_worker_wiring(self):
        self.data["enabled"] = True

        self.write_config()

        config = load_config(self.path)

        with (
            patch(f"{MODULE}.BackupWorker") as worker,
            patch(f"{MODULE}.WorkerState") as state,
            patch(f"{MODULE}.ManualBackupRunner") as runner,
        ):
            worker.return_value.run_once.return_value = (
                "idle"
            )

            result = execute_once(
                config,
                self.directory,
            )

            self.assertEqual(result, "idle")

            worker.return_value.run_once \
                .assert_called_once_with()

            state.assert_called_once_with(
                self.directory / "state"
            )

            self.assertEqual(
                runner.call_args.kwargs["run_root"],
                self.directory / "runs",
            )

            self.assertEqual(
                runner.call_args.kwargs[
                    "canonical"
                ].name,
                "peach_suite_backup.sh",
            )


if __name__ == "__main__":
    unittest.main()
