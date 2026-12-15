"""Local recovery and nightly backup catch-up safeguards."""

import os
import subprocess
import time

from datetime import datetime, timedelta
from pathlib import Path
from uuid import UUID
from zoneinfo import ZoneInfo

from services.master_admin_backup_manual import (
    private_directory,
)

from services.master_admin_backup_worker import (
    WorkerError,
)


PENDING_MARKER = "nightly_check_pending"
CENTRAL = ZoneInfo("America/Chicago")


def latest_boundary(epoch):
    now = datetime.fromtimestamp(epoch, CENTRAL)

    boundary = now.replace(
        hour=22,
        minute=0,
        second=0,
        microsecond=0,
    )

    if now < boundary:
        boundary -= timedelta(days=1)

    return boundary.timestamp()


def _pid_is_live(pid):
    # Check the process and its process group.
    # An uncertain result must be treated as active.
    for probe in (os.kill, os.killpg):
        try:
            probe(pid, 0)
            return True

        except ProcessLookupError:
            continue

        except OSError:
            return True

    return False


def _valid_run_directory(directory):
    try:
        return (
            str(UUID(directory.name)) == directory.name
            and not directory.is_symlink()
            and directory.is_dir()
        )

    except ValueError:
        return False


def _nightly_current(log_directory, boundary):
    marker = (
        log_directory / "last_core_backup_success"
    )

    try:
        return marker.stat().st_mtime >= boundary

    except FileNotFoundError:
        return False


def maintain_backups(
    runner,
    scheduled_wrapper,
    *,
    now_fn=time.time,
):
    root = runner.run_root

    if not root.exists():
        return

    root = private_directory(root).resolve()

    for directory in sorted(root.iterdir()):
        if not _valid_run_directory(directory):
            continue

        pending = directory / PENDING_MARKER

        if not pending.is_file():
            continue

        private_directory(directory)

        if pending.is_symlink():
            raise WorkerError("invalid_recovery_marker")

        started = int(
            pending.read_text(encoding="ascii").strip()
        )

        pid_path = directory / "pid"

        if pid_path.is_symlink():
            raise WorkerError("invalid_recovery_pid")

        pid = int(
            pid_path.read_text(encoding="ascii").strip()
        )

        if pid <= 1 or started <= 0:
            raise WorkerError("invalid_recovery_record")

        try:
            owned_lock = (
                os.readlink(runner.lock) == str(directory)
            )

        except OSError:
            owned_lock = False

        if _pid_is_live(pid):
            if not owned_lock:
                raise WorkerError(
                    "active_backup_lock_missing"
                )

            continue

        if owned_lock:
            # Remove only our exact manual lock.
            # Never delete the scheduler's regular directory.
            try:
                if (
                    os.readlink(runner.lock)
                    == str(directory)
                ):
                    runner.lock.unlink()

            except (FileNotFoundError, IsADirectoryError):
                pass

        if os.path.lexists(runner.lock):
            # Another execution owns the shared lock.
            continue

        now = now_fn()
        boundary = latest_boundary(now)

        start_date = datetime.fromtimestamp(
            started, CENTRAL
        ).date()

        boundary_date = datetime.fromtimestamp(
            boundary, CENTRAL
        ).date()

        may_affect_nightly = (
            started <= boundary
            or start_date == boundary_date
        )

        if (
            not may_affect_nightly
            or _nightly_current(
                runner.log_directory,
                boundary,
            )
        ):
            pending.unlink()
            continue

        # Use the existing scheduler's eligibility checks.
        # Never use --force for a nightly catch-up.
        wrapper = Path(scheduled_wrapper)

        if not wrapper.is_file() or not os.access(
            wrapper, os.X_OK
        ):
            raise WorkerError(
                "scheduled_backup_wrapper_unavailable"
            )

        log_path = directory / "nightly_catchup.log"

        with log_path.open("ab") as log:
            result = subprocess.run(
                [str(wrapper)],
                cwd=Path.home(),
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=log,
                check=False,
            )

        if result.returncode != 0:
            # Do not repeatedly retry a failed full backup
            # on every 30-second worker poll.
            pending.unlink()

            raise WorkerError(
                "nightly_catchup_failed"
            )

        if _nightly_current(
            runner.log_directory,
            boundary,
        ):
            pending.unlink()

        # A zero exit without a current success marker
        # is not treated as a completed nightly backup.
