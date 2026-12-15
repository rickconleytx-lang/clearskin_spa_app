"""Independent completion tracking for manual PSP backups.

The canonical nightly backup source is never modified.
Derived scripts must remain in private local execution directories.
"""

import argparse
import json
import os
import re
import stat
import tempfile

from datetime import datetime, timezone
from pathlib import Path


class ManualBackupError(RuntimeError):
    pass


def build_manual_script(source):
    replacements = (
        (
            'BACKUP_STATUS_WRITER="$HOME/clearskin_spa_app/'
            'peach_suite_backup_status.py"',
            'BACKUP_STATUS_WRITER='
            '"${PSP_MANUAL_BACKUP_STATUS_WRITER:?}"',
            True,
        ),
        (
            'CORE_SUCCESS_FILE="$LOG_DIR/'
            'last_core_backup_success"',
            'CORE_SUCCESS_FILE="$PSP_MANUAL_BACKUP_RUN_DIR/'
            'last_core_backup_success"',
            True,
        ),
        (
            '$LOG_DIR/last_${name}_backup_success',
            '$PSP_MANUAL_BACKUP_RUN_DIR/'
            'last_${name}_backup_success',
            False,
        ),
        (
            '$LOG_DIR/${name}_sync_pending',
            '$PSP_MANUAL_BACKUP_RUN_DIR/'
            '${name}_sync_pending',
            False,
        ),
    )

    result = source

    for old, new, exactly_one in replacements:
        count = result.count(old)

        if count == 0 or (exactly_one and count != 1):
            raise ManualBackupError(
                "canonical_script_anchor_mismatch"
            )

        result = result.replace(old, new)

    protected_references = (
        '$LOG_DIR/last_core_backup_success',
        '$LOG_DIR/last_${name}_backup_success',
        '$LOG_DIR/${name}_sync_pending',
        'current_backup_status.json',
        'peach_suite_backup_status.py',
    )

    if any(
        reference in result
        for reference in protected_references
    ):
        raise ManualBackupError(
            "unexpected_scheduled_status_reference"
        )

    return result


def private_directory(directory):
    directory = Path(directory)

    info = directory.lstat()

    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.getuid()
        or stat.S_IMODE(info.st_mode) & 0o077
    ):
        raise ManualBackupError(
            "insecure_manual_backup_directory"
        )

    return directory


def write_manual_status(
    directory,
    status,
    *,
    icloud="unknown",
    peachvault="unknown",
    failure_code=None,
):
    directory = private_directory(directory)

    path = directory / "manual_backup_status.json"

    now = datetime.now(timezone.utc).isoformat()

    if status not in ("running", "success", "failed"):
        raise ManualBackupError("invalid_status")

    if any(
        value not in ("unknown", "success", "failed")
        for value in (icloud, peachvault)
    ):
        raise ManualBackupError(
            "invalid_destination_status"
        )

    if status == "running":
        if path.exists() or path.is_symlink():
            raise ManualBackupError(
                "manual_status_already_exists"
            )

        if (
            icloud != "unknown"
            or peachvault != "unknown"
            or failure_code is not None
        ):
            raise ManualBackupError(
                "invalid_running_status"
            )

        started_at = now
        finished_at = None

    else:
        if not path.is_file() or path.is_symlink():
            raise ManualBackupError(
                "manual_start_status_missing"
            )

        previous = json.loads(
            path.read_text(encoding="utf-8")
        )

        if previous.get("run_status") != "running":
            raise ManualBackupError(
                "invalid_status_transition"
            )

        started_at = previous["run_started_at"]
        finished_at = now

        if status == "success":
            if (
                icloud != "success"
                or peachvault != "success"
                or failure_code is not None
            ):
                raise ManualBackupError(
                    "incomplete_backup_success"
                )

        elif (
            not isinstance(failure_code, str)
            or not re.fullmatch(
                r"[a-z0-9_]{1,64}",
                failure_code,
            )
        ):
            raise ManualBackupError(
                "invalid_failure_code"
            )

    payload = {
        "run_status": status,
        "run_started_at": started_at,
        "run_finished_at": finished_at,
        "last_success_at": (
            now if status == "success" else None
        ),
        "icloud_status": icloud,
        "peachvault_status": peachvault,
        "failure_code": failure_code,
    }

    temporary = None

    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=directory,
            prefix=".manual_status.",
            delete=False,
        ) as handle:
            temporary = handle.name

            json.dump(
                payload,
                handle,
                separators=(",", ":"),
            )

            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())

        os.replace(temporary, path)
        temporary = None

        directory_fd = os.open(
            directory,
            os.O_RDONLY | os.O_DIRECTORY,
        )

        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)

    finally:
        if temporary is not None:
            os.unlink(temporary)

    return payload


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument(
        "status",
        choices=("running", "success", "failed"),
    )

    parser.add_argument(
        "--icloud",
        default="unknown",
    )

    parser.add_argument(
        "--peachvault",
        default="unknown",
    )

    parser.add_argument("--failure-code")

    args = parser.parse_args()

    directory = os.environ.get(
        "PSP_MANUAL_BACKUP_RUN_DIR"
    )

    if not directory:
        raise SystemExit(
            "Manual backup directory required."
        )

    try:
        write_manual_status(
            directory,
            args.status,
            icloud=args.icloud,
            peachvault=args.peachvault,
            failure_code=args.failure_code,
        )

    except Exception as exc:
        raise SystemExit(
            f"Manual backup status error: "
            f"{type(exc).__name__}"
        ) from None


if __name__ == "__main__":
    main()
