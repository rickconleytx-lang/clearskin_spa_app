"""Local entry point for the PSP manual backup worker."""

import argparse
import json
import os
import re
import stat
import sys

from pathlib import Path

from services.master_admin_backup_manual import (
    private_directory,
)

from services.master_admin_backup_runner import (
    ManualBackupRunner,
)

from services.master_admin_backup_worker import (
    BackupWorker,
    SignedTransport,
    WorkerState,
    WorkerError,
)


from services.master_admin_backup_safeguards import (
    maintain_backups,
)


MAX_CONFIG_BYTES = 4096


def default_config_path():
    return (
        Path.home()
        / ".config"
        / "psp-manual-backup"
        / "worker.json"
    )


def unique_object(pairs):
    result = {}

    for key, value in pairs:
        if key in result:
            raise WorkerError("duplicate_config_field")

        result[key] = value

    return result


def load_config(path):
    path = Path(path)

    private_directory(path.parent)

    fd = os.open(
        path,
        os.O_RDONLY |
        os.O_NOFOLLOW |
        os.O_NONBLOCK,
    )

    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())

        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) & 0o077
        ):
            raise WorkerError(
                "insecure_worker_configuration"
            )

        raw = handle.read(MAX_CONFIG_BYTES + 1)

    if not 1 <= len(raw) <= MAX_CONFIG_BYTES:
        raise WorkerError("invalid_config_size")

    data = json.loads(
        raw.decode("utf-8"),
        object_pairs_hook=unique_object,
    )

    required = {
        "origin",
        "hmac_key",
        "enabled",
    }

    if (
        not isinstance(data, dict)
        or set(data) != required
    ):
        raise WorkerError("invalid_config_fields")

    if type(data["enabled"]) is not bool:
        raise WorkerError("invalid_activation_setting")

    origin = data["origin"]
    key = data["hmac_key"]

    if (
        not isinstance(origin, str)
        or not isinstance(key, str)
        or not re.fullmatch(
            r"[0-9a-fA-F]{64}", key
        )
    ):
        raise WorkerError("invalid_worker_configuration")

    signing_key = bytes.fromhex(key)

    # Validate HTTPS configuration without a network request.
    SignedTransport(origin, signing_key)

    return {
        "origin": origin,
        "signing_key": signing_key,
        "enabled": data["enabled"],
    }


def execute_once(config, directory):
    enabled = config["enabled"] is True

    if not enabled and not (directory / "runs").exists():
        return "disabled"

    home = Path.home()

    state = WorkerState(
        directory / "state"
    )

    runner = ManualBackupRunner(
        canonical=(
            home
            / "clearskin_spa_app"
            / "peach_suite_backup.sh"
        ),
        log_directory=(
            home
            / "PostgresBackups"
            / "Logs"
        ),
        run_root=directory / "runs",
    )

    def maintenance():
        maintain_backups(
            runner,
            home
            / "clearskin_spa_app"
            / "peach_suite_backup_due.sh",
        )

    if not enabled:
        # Finish outstanding local recovery without
        # accepting new remote requests.
        with state.locked():
            maintenance()

        return "disabled"

    transport = SignedTransport(
        config["origin"],
        config["signing_key"],
    )

    worker = BackupWorker(
        state=state,
        transport=transport,
        readiness=runner.ready,
        runner=runner,
        maintenance=maintenance,
    )

    return worker.run_once()


def main(argv=None):
    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--config",
        type=Path,
        default=default_config_path(),
    )

    modes = parser.add_mutually_exclusive_group(
        required=True
    )

    modes.add_argument(
        "--check-config",
        action="store_true",
    )

    modes.add_argument(
        "--once",
        action="store_true",
    )

    args = parser.parse_args(argv)

    os.umask(0o077)

    try:
        config = load_config(args.config)

        if args.check_config:
            print("PASS: Worker configuration valid.")
            print(
                "Activation:",
                "enabled"
                if config["enabled"]
                else "disabled",
            )
            return 0

        result = execute_once(
            config,
            args.config.parent,
        )

        print(f"Manual backup worker: {result}")

        return 0

    except Exception as exc:
        # Do not print configuration contents,
        # credentials, or raw network errors.
        print(
            f"Manual backup worker error: "
            f"{type(exc).__name__}",
            file=sys.stderr,
        )

        return 1


if __name__ == "__main__":
    raise SystemExit(main())
