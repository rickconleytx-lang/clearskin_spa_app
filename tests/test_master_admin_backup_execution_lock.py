import os
import subprocess
import sys
import tempfile
import time
import unittest

from pathlib import Path

from services.master_admin_backup_execution_lock import (
    LOCK_FILENAME,
    execution_lock,
)


WRAPPER = Path(
    "peach_suite_backup_due.sh"
).resolve()


class BackupExecutionLockTest(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)

        self.home = Path(self.temp.name).resolve()

        self.logs = self.home / "PostgresBackups" / "Logs"

        self.logs.mkdir(parents=True)

        source = self.home / "clearskin_spa_app"
        source.mkdir()

        self.started = self.home / "synthetic_started"
        self.release = self.home / "synthetic_release"
        self.hold = self.home / "synthetic_hold"

        script = source / "peach_suite_backup.sh"

        script.write_text(
            """#!/bin/bash
set -euo pipefail

printf 'executed\\n' >> "$HOME/synthetic_started"

if [[ -f "$HOME/synthetic_hold" ]]; then
    for attempt in {1..200}; do
        [[ -f "$HOME/synthetic_release" ]] && break
        sleep 0.05
    done

    [[ -f "$HOME/synthetic_release" ]]
fi

touch "$HOME/PostgresBackups/Logs/last_core_backup_success"
""",
            encoding="utf-8",
        )

        script.chmod(0o700)

    def start_scheduler(self):
        env = dict(os.environ)
        env["HOME"] = str(self.home)

        process = subprocess.Popen(
            [
                "/bin/bash",
                str(WRAPPER),
                "--force",
            ],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )

        self.addCleanup(self.stop_process, process)

        return process

    def stop_process(self, process):
        self.release.touch()

        if process.poll() is None:
            try:
                process.communicate(timeout=15)
            except subprocess.TimeoutExpired:
                process.kill()
                process.communicate()

    def wait_for_start(self):
        deadline = time.monotonic() + 10

        while not self.started.exists():
            if time.monotonic() >= deadline:
                self.fail(
                    "Synthetic scheduled backup did not start."
                )

            time.sleep(0.05)

    def finish_scheduler(self, process):
        output, _ = process.communicate(timeout=15)

        self.assertEqual(
            process.returncode,
            0,
            output.decode(errors="replace"),
        )

        self.assertEqual(
            self.started.read_text().splitlines(),
            ["executed"],
        )

    def test_manual_first_scheduler_waits(self):
        with execution_lock(self.logs) as fd:
            self.assertIsNotNone(fd)

            process = self.start_scheduler()

            time.sleep(0.5)

            self.assertIsNone(process.poll())
            self.assertFalse(self.started.exists())

        self.finish_scheduler(process)

        with execution_lock(self.logs) as fd:
            self.assertIsNotNone(fd)

    def test_scheduler_first_manual_cannot_acquire(self):
        self.hold.touch()

        process = self.start_scheduler()

        self.wait_for_start()

        with execution_lock(self.logs) as fd:
            self.assertIsNone(fd)

        self.release.touch()

        self.finish_scheduler(process)

        with execution_lock(self.logs) as fd:
            self.assertIsNotNone(fd)

    def test_child_preserves_execution_lock(self):
        with execution_lock(self.logs) as fd:
            self.assertIsNotNone(fd)

            process = subprocess.Popen(
                [
                    sys.executable,
                    "-c",
                    "import sys; sys.stdin.read()",
                ],
                stdin=subprocess.PIPE,
                pass_fds=(fd,),
            )

        try:
            # Parent has closed its descriptor, but
            # the synthetic backup child remains alive.
            with execution_lock(self.logs) as fd:
                self.assertIsNone(fd)

            self.assertTrue(
                (self.logs / LOCK_FILENAME).is_file()
            )

        finally:
            process.communicate(timeout=10)

        with execution_lock(self.logs) as fd:
            self.assertIsNotNone(fd)


if __name__ == "__main__":
    unittest.main()
