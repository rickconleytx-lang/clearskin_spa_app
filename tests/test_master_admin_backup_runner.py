import hashlib
import os
import shlex
import sys
import tempfile
import unittest

from pathlib import Path
from uuid import uuid4

from services.master_admin_backup_runner import (
    ManualBackupRunner,
)


class ManualBackupRunnerTest(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(
            prefix="psp-backup-runner-test."
        )

        self.addCleanup(self.temp.cleanup)

        self.root = Path(self.temp.name)

        self.logs = self.root / "logs"
        self.logs.mkdir(mode=0o700)

        self.runs = self.root / "runs"

        self.canonical = self.root / "backup.sh"

        self.marker = (
            self.logs / "last_core_backup_success"
        )

        self.marker.write_text("nightly-success\n")

        source = r'''
set -euo pipefail

LOG_DIR=TEST_LOG_DIRECTORY

BACKUP_STATUS_WRITER="$HOME/clearskin_spa_app/peach_suite_backup_status.py"

CORE_SUCCESS_FILE="$LOG_DIR/last_core_backup_success"

name=icloud

PYTHON_COMMAND "$BACKUP_STATUS_WRITER" running

/bin/sleep 0.25

printf '%s\n' 'manual-success' > "$CORE_SUCCESS_FILE"

printf '%s\n' 'manual-cloud' > "$LOG_DIR/last_${name}_backup_success"

rm -f "$LOG_DIR/${name}_sync_pending"

PYTHON_COMMAND "$BACKUP_STATUS_WRITER" success \
    --icloud success --peachvault success
'''

        source = source.replace(
            "TEST_LOG_DIRECTORY",
            shlex.quote(str(self.logs)),
        ).replace(
            "PYTHON_COMMAND",
            shlex.quote(sys.executable),
        )

        self.canonical.write_text(source)

        self.fingerprint = hashlib.sha256(
            self.canonical.read_bytes()
        ).hexdigest()

        self.runner = ManualBackupRunner(
            canonical=self.canonical,
            log_directory=self.logs,
            run_root=self.runs,
            approved_sha256=self.fingerprint,
            heartbeat_interval=0.02,
        )

    def test_execution_and_shared_lock(self):
        identifier = str(uuid4())
        observed = []

        def heartbeat():
            lock = (
                self.logs / "backup_scheduler.lock"
            )

            if lock.is_dir():
                pid = int(
                    (lock / "pid").read_text()
                )

                os.kill(pid, 0)

                observed.append(
                    not self.runner.ready()
                )

            return True

        result = self.runner(
            identifier,
            heartbeat,
        )

        self.assertEqual(
            result["status"], "succeeded"
        )

        self.assertTrue(any(observed))

        self.assertTrue(self.runner.ready())

        self.assertEqual(
            self.marker.read_text(),
            "nightly-success\n",
        )

        directory = self.runs / identifier

        self.assertTrue(
            (
                directory / "last_core_backup_success"
            ).is_file()
        )

        self.assertFalse(
            (directory / "manual_backup.sh").exists()
        )

    def test_existing_lock_preserved(self):
        lock = (
            self.logs / "backup_scheduler.lock"
        )

        lock.mkdir()

        pid = lock / "pid"

        pid.write_text(str(os.getpid()))

        result = self.runner(
            str(uuid4()),
            lambda: True,
        )

        self.assertEqual(
            result["failure_code"],
            "backup_already_running",
        )

        self.assertEqual(
            pid.read_text(),
            str(os.getpid()),
        )

        self.assertFalse(self.runs.exists())

    def test_changed_script_rejected(self):
        self.canonical.write_text(
            "#!/bin/bash\nexit 0\n"
        )

        result = self.runner(
            str(uuid4()),
            lambda: True,
        )

        self.assertEqual(
            result["failure_code"],
            "approved_script_unavailable",
        )

        self.assertFalse(self.runs.exists())


if __name__ == "__main__":
    unittest.main()
