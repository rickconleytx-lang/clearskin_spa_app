"""Execute an approved manual backup with independent status tracking."""

import hashlib
import json
import os

from services.master_admin_backup_execution_lock import (
    execution_lock,
)
import stat
import subprocess
import time

from pathlib import Path
from uuid import UUID

from services.master_admin_backup_manual import (
    build_manual_script,
    private_directory,
)

from services.master_admin_backup_worker import (
    unverified,
    validate_result,
)


APPROVED_SCRIPT_SHA256 = (
    "42c360b79368117c0bfccae2c44d733767"
    "ff69c186b53ddd6e3d9fc65750fe57"
)


def failed(code):
    return {
        "status": "failed",
        "icloud_status": "unknown",
        "peachvault_status": "unknown",
        "failure_code": code,
    }


def private_write(path, content):
    fd = os.open(
        path,
        os.O_WRONLY | os.O_CREAT |
        os.O_EXCL | os.O_NOFOLLOW,
        0o600,
    )

    with os.fdopen(fd, "wb") as handle:
        handle.write(content)
        handle.flush()
        os.fsync(handle.fileno())


class ManualBackupRunner:

    def __init__(
        self,
        *,
        canonical,
        log_directory,
        run_root,
        approved_sha256=APPROVED_SCRIPT_SHA256,
        heartbeat_interval=30,
    ):
        self.canonical = Path(canonical)
        self.log_directory = Path(log_directory)
        self.run_root = Path(run_root)
        self.approved_sha256 = approved_sha256
        self.heartbeat_interval = heartbeat_interval

        self.lock = (
            self.log_directory / "backup_scheduler.lock"
        )

    def ready(self):
        # Do not remove or replace an existing scheduler lock.
        with execution_lock(
            self.log_directory,
            blocking=False,
        ) as fd:
            return (
                fd is not None
                and not os.path.lexists(self.lock)
            )

    def _approved_source(self):
        fd = os.open(
            self.canonical,
            os.O_RDONLY | os.O_NOFOLLOW,
        )

        with os.fdopen(fd, "rb") as handle:
            info = os.fstat(handle.fileno())

            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) & 0o022
            ):
                raise ValueError("insecure_backup_source")

            source = handle.read(1024 * 1024 + 1)

        if len(source) > 1024 * 1024:
            raise ValueError("backup_source_too_large")

        if (
            hashlib.sha256(source).hexdigest()
            != self.approved_sha256
        ):
            raise ValueError("backup_source_changed")

        return source.decode("utf-8")

    def _release_lock(self, directory):
        try:
            if os.readlink(self.lock) == str(directory):
                self.lock.unlink()

        except (FileNotFoundError, OSError):
            # Never remove another process's regular directory.
            pass

    def _completion(self, directory, exit_code):
        path = directory / "manual_backup_status.json"

        try:
            if path.is_symlink():
                return unverified("invalid_completion_record")

            data = json.loads(
                path.read_text(encoding="utf-8")
            )

            if (
                exit_code == 0
                and data.get("run_status") == "success"
                and data.get("run_started_at")
                and data.get("run_finished_at")
                and (
                    directory / "last_core_backup_success"
                ).is_file()
            ):
                return validate_result({
                    "status": "succeeded",
                    "icloud_status": data.get("icloud_status"),
                    "peachvault_status": data.get(
                        "peachvault_status"
                    ),
                    "failure_code": data.get("failure_code"),
                })

            if (
                exit_code != 0
                and data.get("run_status") == "failed"
            ):
                return validate_result({
                    "status": "failed",
                    "icloud_status": data.get("icloud_status"),
                    "peachvault_status": data.get(
                        "peachvault_status"
                    ),
                    "failure_code": data.get("failure_code"),
                })

        except Exception:
            return unverified("completion_record_unavailable")

        return unverified("completion_not_confirmed")

    def __call__(self, identifier, heartbeat):
        with execution_lock(
            self.log_directory,
            blocking=False,
        ) as execution_fd:

            if execution_fd is None:
                return failed('backup_already_running')

            identifier = str(UUID(str(identifier)))

            if not (not os.path.lexists(self.lock)):
                return failed("backup_already_running")

            try:
                source = self._approved_source()
                derived = build_manual_script(source)

            except Exception:
                return failed("approved_script_unavailable")

            self.run_root.mkdir(
                mode=0o700,
                parents=True,
                exist_ok=True,
            )

            root = private_directory(
                self.run_root
            ).resolve()

            directory = root / identifier
            directory.mkdir(mode=0o700)

            script = directory / "manual_backup.sh"
            output = directory / "execution.log"
            pending = directory / "nightly_check_pending"

            status_writer = (
                Path(__file__).resolve().parent
                / "master_admin_backup_manual.py"
            )

            process = None
            owns_lock = False

            try:
                private_write(
                    script,
                    derived.encode("utf-8"),
                )

                syntax = subprocess.run(
                    ["/bin/bash", "-n", str(script)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=False,
                )

                if syntax.returncode != 0:
                    return failed("invalid_backup_script")

                environment = {
                    **os.environ,
                    "PSP_MANUAL_BACKUP_RUN_DIR": str(directory),
                    "PSP_MANUAL_BACKUP_STATUS_WRITER":
                        str(status_writer),
                }

                environment.pop(
                    "PSP_MANUAL_BACKUP_HMAC_KEY", None
                )

                private_write(output, b"")

                with output.open("ab", buffering=0) as log:
                    # The child waits for permission before executing.
                    # Its PID is retained when bash executes the script.
                    process = subprocess.Popen(
                        [
                            "/bin/bash",
                            "-c",
                            'IFS= read -r command || exit 125; '
                            '[ "$command" = "start" ] || exit 125; '
                            'exec /bin/bash "$1" </dev/null',
                            "psp-manual-backup",
                            str(script),
                        ],
                        stdin=subprocess.PIPE,
                        pass_fds=(execution_fd,),
                        stdout=log,
                        stderr=log,
                        text=True,
                        env=environment,
                        start_new_session=True,
                    )

                    private_write(
                        directory / "pid",
                        f"{process.pid}\n".encode("ascii"),
                    )

                    private_write(
                        pending,
                        f"{int(time.time())}\n".encode("ascii"),
                    )

                    try:
                        # Publish a fully initialized lock atomically.
                        # Existing scheduler locks cannot be overwritten.
                        os.symlink(
                            directory,
                            self.lock,
                            target_is_directory=True,
                        )

                        owns_lock = True

                    except FileExistsError:
                        process.stdin.close()
                        process.wait(timeout=10)

                        return failed("backup_already_running")

                    process.stdin.write("start\n")
                    process.stdin.flush()
                    process.stdin.close()

                    while True:
                        try:
                            exit_code = process.wait(
                                timeout=self.heartbeat_interval
                            )
                            break

                        except subprocess.TimeoutExpired:
                            try:
                                heartbeat()
                            except Exception:
                                # Reporting failure must not interrupt
                                # an otherwise functioning backup.
                                pass

                return self._completion(
                    directory, exit_code
                )

            finally:
                if (
                    process is not None
                    and process.stdin is not None
                    and not process.stdin.closed
                ):
                    process.stdin.close()

                child_stopped = (
                    process is None
                    or process.poll() is not None
                )

                # Preserve execution protection if a child is still
                # running following a worker interruption.
                if child_stopped:
                    if owns_lock:
                        self._release_lock(directory)
                    else:
                        pending.unlink(missing_ok=True)

                    script.unlink(missing_ok=True)
