import os
import tempfile
import unittest

from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from services.master_admin_backup_safeguards import (
    CENTRAL,
    PENDING_MARKER,
    maintain_backups,
)


MODULE = "services.master_admin_backup_safeguards"


class BackupSafeguardsTest(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(
            prefix="psp-backup-safeguards-test."
        )

        self.addCleanup(self.temp.cleanup)

        root = Path(self.temp.name).resolve()

        self.logs = root / "logs"
        self.logs.mkdir(mode=0o700)

        self.runs = root / "runs"
        self.runs.mkdir(mode=0o700)

        self.directory = self.runs / str(uuid4())
        self.directory.mkdir(mode=0o700)

        self.lock = (
            self.logs / "backup_scheduler.lock"
        )

        self.marker = (
            self.logs / "last_core_backup_success"
        )

        self.marker.write_text("nightly\n")

        self.wrapper = root / "scheduled-wrapper.sh"
        self.wrapper.write_text("#!/bin/bash\nexit 0\n")
        self.wrapper.chmod(0o700)

        self.runner = SimpleNamespace(
            run_root=self.runs,
            log_directory=self.logs,
            lock=self.lock,
        )

        self.pending = (
            self.directory / PENDING_MARKER
        )

        (self.directory / "pid").write_text("12345\n")

    def epoch(self, day, hour, minute=0):
        return int(datetime(
            2026, 12, day, hour, minute,
            tzinfo=CENTRAL,
        ).timestamp())

    def started(self, hour, minute=0):
        self.pending.write_text(
            str(self.epoch(13, hour, minute))
        )

    def nightly_at(self, day, hour):
        epoch = self.epoch(day, hour)
        os.utime(self.marker, (epoch, epoch))

    def maintain(self, hour, minute=0):
        maintain_backups(
            self.runner,
            self.wrapper,
            now_fn=lambda: self.epoch(
                13, hour, minute
            ),
        )

    def test_daytime_manual_no_extra_backup(self):
        self.started(16)
        self.nightly_at(12, 22)

        with (
            patch(f"{MODULE}._pid_is_live", return_value=False),
            patch(f"{MODULE}.subprocess.run") as run,
        ):
            self.maintain(16, 10)
            run.assert_not_called()

        self.assertFalse(self.pending.exists())

    def test_live_manual_lock_preserved(self):
        self.started(21, 59)

        self.lock.symlink_to(
            self.directory,
            target_is_directory=True,
        )

        with (
            patch(f"{MODULE}._pid_is_live", return_value=True),
            patch(f"{MODULE}.subprocess.run") as run,
        ):
            self.maintain(22, 1)
            run.assert_not_called()

        self.assertTrue(self.lock.is_symlink())
        self.assertTrue(self.pending.exists())

    def test_stale_manual_lock_and_nightly_catchup(self):
        self.started(21, 59)
        self.nightly_at(12, 22)

        self.lock.symlink_to(
            self.directory,
            target_is_directory=True,
        )

        def simulated_backup(command, **kwargs):
            self.assertEqual(
                command,
                [str(self.wrapper)],
            )

            self.assertFalse(
                os.path.lexists(self.lock)
            )

            self.nightly_at(13, 22)

            return SimpleNamespace(returncode=0)

        with (
            patch(f"{MODULE}._pid_is_live", return_value=False),
            patch(
                f"{MODULE}.subprocess.run",
                side_effect=simulated_backup,
            ) as run,
        ):
            self.maintain(22, 5)
            run.assert_called_once()

        self.assertFalse(
            os.path.lexists(self.lock)
        )

        self.assertFalse(self.pending.exists())


if __name__ == "__main__":
    unittest.main()
