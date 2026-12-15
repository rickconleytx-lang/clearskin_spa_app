import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest

from pathlib import Path

from services.master_admin_backup_manual import (
    ManualBackupError,
    build_manual_script,
    write_manual_status,
)


class ManualBackupTest(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(
            prefix="psp-manual-backup-test."
        )

        self.addCleanup(self.temp.cleanup)

        self.root = Path(self.temp.name)

        self.nightly = self.root / "nightly"
        self.manual = self.root / "manual"

        self.nightly.mkdir(mode=0o700)
        self.manual.mkdir(mode=0o700)

    def test_manual_and_nightly_independence(self):
        protected = {
            "last_core_backup_success": b"nightly-core",
            "last_icloud_backup_success": b"nightly-cloud",
            "icloud_sync_pending": b"nightly-pending",
            "current_backup_status.json": b"nightly-status",
        }

        for name, content in protected.items():
            (self.nightly / name).write_bytes(content)

        source = r'''
set -euo pipefail

LOG_DIR="$TEST_NIGHTLY_DIR"

BACKUP_STATUS_WRITER="$HOME/clearskin_spa_app/peach_suite_backup_status.py"

CORE_SUCCESS_FILE="$LOG_DIR/last_core_backup_success"

name=icloud

PYTHON_COMMAND "$BACKUP_STATUS_WRITER" running

printf '%s\n' 'manual-completed' > "$CORE_SUCCESS_FILE"

printf '%s\n' 'manual-cloud' > "$LOG_DIR/last_${name}_backup_success"

rm -f "$LOG_DIR/${name}_sync_pending"

PYTHON_COMMAND "$BACKUP_STATUS_WRITER" success \
    --icloud success --peachvault success
'''

        source = source.replace(
            "PYTHON_COMMAND",
            shlex.quote(sys.executable),
        )

        derived = build_manual_script(source)

        adapter = (
            Path(__file__).resolve().parents[1]
            / "services"
            / "master_admin_backup_manual.py"
        )

        environment = {
            **os.environ,
            "TEST_NIGHTLY_DIR": str(self.nightly),
            "PSP_MANUAL_BACKUP_RUN_DIR": str(self.manual),
            "PSP_MANUAL_BACKUP_STATUS_WRITER": str(adapter),
        }

        subprocess.run(
            ["/bin/bash"],
            input=derived,
            text=True,
            env=environment,
            check=True,
        )

        for name, content in protected.items():
            self.assertEqual(
                (self.nightly / name).read_bytes(),
                content,
            )

        self.assertTrue(
            (
                self.manual / "last_core_backup_success"
            ).is_file()
        )

        self.assertTrue(
            (
                self.manual / "last_icloud_backup_success"
            ).is_file()
        )

        status = json.loads(
            (
                self.manual / "manual_backup_status.json"
            ).read_text()
        )

        self.assertEqual(
            status["run_status"], "success"
        )

        self.assertEqual(
            status["icloud_status"], "success"
        )

        self.assertEqual(
            status["peachvault_status"], "success"
        )

    def test_failure_and_false_success(self):
        write_manual_status(
            self.manual,
            "running",
        )

        with self.assertRaises(ManualBackupError):
            write_manual_status(
                self.manual,
                "success",
                icloud="success",
                peachvault="failed",
            )

        result = write_manual_status(
            self.manual,
            "failed",
            icloud="success",
            peachvault="failed",
            failure_code="peachvault_failed",
        )

        self.assertEqual(
            result["run_status"], "failed"
        )

        self.assertIsNone(
            result["last_success_at"]
        )

        with self.assertRaises(ManualBackupError):
            write_manual_status(
                self.manual,
                "running",
            )

    def test_incompatible_source_rejected(self):
        with self.assertRaises(ManualBackupError):
            build_manual_script(
                "#!/bin/bash\nexit 0\n"
            )


if __name__ == "__main__":
    unittest.main()
