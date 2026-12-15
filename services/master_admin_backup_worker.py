"""Manual backup worker communication and execution coordination.

The backup runner and readiness check are injected separately.
Importing this module never executes a backup or opens a connection.
"""

import fcntl
import hashlib
import hmac
import json
import os
import re
import sqlite3
import stat
import time

from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import (
    Request,
    HTTPRedirectHandler,
    build_opener,
)
from uuid import UUID


POLL_PATH = "/api/backup-worker/poll"
RESULT_PATH = "/api/backup-worker/result"

WORKER_VERSION = "1.0.0"
MAX_RESPONSE_BYTES = 65536


class WorkerError(RuntimeError):
    pass


class NoRedirect(HTTPRedirectHandler):

    def redirect_request(self, *args, **kwargs):
        return None


class SignedTransport:

    def __init__(self, origin, key):
        parsed = urlsplit(origin)

        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.path not in ("", "/")
            or parsed.query
            or parsed.fragment
        ):
            raise WorkerError("https_origin_required")

        if not isinstance(key, bytes) or len(key) != 32:
            raise WorkerError("invalid_signing_key")

        self.origin = origin.rstrip("/")
        self.key = key
        self.opener = build_opener(NoRedirect())

    def post(self, path, payload):
        if path not in (POLL_PATH, RESULT_PATH):
            raise WorkerError("invalid_worker_endpoint")

        raw = json.dumps(
            payload,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")

        timestamp = str(int(time.time()))

        message = (
            f"v1\nPOST\n{path}\n{timestamp}\n"
        ).encode("ascii") + raw

        signature = hmac.new(
            self.key,
            message,
            hashlib.sha256,
        ).hexdigest()

        request = Request(
            self.origin + path,
            data=raw,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "X-PSP-Backup-Timestamp": timestamp,
                "X-PSP-Backup-Signature": signature,
            },
        )

        try:
            with self.opener.open(
                request, timeout=10
            ) as response:
                body = response.read(
                    MAX_RESPONSE_BYTES + 1
                )

                if len(body) > MAX_RESPONSE_BYTES:
                    raise WorkerError("response_too_large")

            result = json.loads(body)

        except Exception:
            raise WorkerError(
                "worker_communication_failed"
            ) from None

        if (
            not isinstance(result, dict)
            or result.get("success") is not True
        ):
            raise WorkerError("invalid_worker_response")

        return result


class WorkerState:

    def __init__(self, directory):
        self.directory = Path(directory)

        self.directory.mkdir(
            mode=0o700,
            parents=True,
            exist_ok=True,
        )

        info = self.directory.lstat()

        if (
            not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) & 0o077
        ):
            raise WorkerError(
                "insecure_worker_state_directory"
            )

        self.path = self.directory / "state.sqlite3"

    @contextmanager
    def locked(self):
        lock_path = self.directory / "worker.lock"

        fd = os.open(
            lock_path,
            os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW,
            0o600,
        )

        try:
            info = os.fstat(fd)

            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) & 0o077
            ):
                raise WorkerError(
                    "insecure_worker_lock"
                )

            try:
                fcntl.flock(
                    fd,
                    fcntl.LOCK_EX | fcntl.LOCK_NB,
                )
            except BlockingIOError:
                raise WorkerError(
                    "worker_already_running"
                ) from None

            yield

        finally:
            os.close(fd)

    @contextmanager
    def database(self):
        if not self.path.exists():
            fd = os.open(
                self.path,
                os.O_CREAT | os.O_EXCL |
                os.O_WRONLY | os.O_NOFOLLOW,
                0o600,
            )
            os.close(fd)

        info = self.path.lstat()

        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) & 0o077
        ):
            raise WorkerError("insecure_worker_state_file")

        conn = sqlite3.connect(self.path)

        try:
            conn.execute("PRAGMA synchronous=FULL")
            conn.execute("PRAGMA fullfsync=ON")

            with conn:
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS worker_state (
                        singleton INTEGER PRIMARY KEY
                            CHECK (singleton = 1),
                        sequence INTEGER NOT NULL,
                        journal TEXT
                    )
                """)

                conn.execute("""
                    INSERT OR IGNORE INTO worker_state
                    VALUES (1, 0, NULL)
                """)

                yield conn

        finally:
            conn.close()

    def next_sequence(self):
        with self.database() as conn:
            conn.execute("""
                UPDATE worker_state
                   SET sequence = sequence + 1
                 WHERE singleton = 1
            """)

            return conn.execute("""
                SELECT sequence
                  FROM worker_state
                 WHERE singleton = 1
            """).fetchone()[0]

    def journal(self):
        with self.database() as conn:
            value = conn.execute("""
                SELECT journal
                  FROM worker_state
                 WHERE singleton = 1
            """).fetchone()[0]

        return json.loads(value) if value else None

    def save_journal(self, value):
        encoded = (
            json.dumps(value, separators=(",", ":"))
            if value is not None else None
        )

        with self.database() as conn:
            conn.execute("""
                UPDATE worker_state
                   SET journal = ?
                 WHERE singleton = 1
            """, (encoded,))


def request_id(value):
    try:
        return str(UUID(str(value)))
    except (ValueError, TypeError, AttributeError):
        raise WorkerError("invalid_request_identifier") from None


def unverified(code):
    return {
        "status": "unverified",
        "icloud_status": "unknown",
        "peachvault_status": "unknown",
        "failure_code": code,
    }


def validate_result(result):
    if not isinstance(result, dict):
        raise WorkerError("invalid_backup_result")

    allowed = {
        "status",
        "icloud_status",
        "peachvault_status",
        "failure_code",
    }

    if set(result) - allowed:
        raise WorkerError("invalid_backup_result")

    status = result.get("status")
    icloud = result.get("icloud_status", "unknown")
    vault = result.get("peachvault_status", "unknown")
    failure = result.get("failure_code")

    if status not in (
        "succeeded", "failed", "unverified"
    ):
        raise WorkerError("invalid_backup_result")

    if any(
        value not in ("unknown", "success", "failed")
        for value in (icloud, vault)
    ):
        raise WorkerError("invalid_destination_result")

    if status == "succeeded":
        if (
            icloud != "success"
            or vault != "success"
            or failure is not None
        ):
            raise WorkerError("incomplete_backup_result")

    elif (
        not isinstance(failure, str)
        or not re.fullmatch(
            r"[a-z0-9_]{1,64}", failure
        )
    ):
        raise WorkerError("invalid_failure_code")

    return {
        "status": status,
        "icloud_status": icloud,
        "peachvault_status": vault,
        "failure_code": failure,
    }


class BackupWorker:

    def __init__(
        self,
        state,
        transport,
        readiness,
        runner,
        maintenance=None,
    ):
        self.state = state
        self.transport = transport
        self.readiness = readiness
        self.runner = runner
        self.maintenance = maintenance

    def _post(self, path, **payload):
        return self.transport.post(
            path,
            {
                "worker_version": WORKER_VERSION,
                "sequence": self.state.next_sequence(),
                **payload,
            },
        )

    def _poll(self, ready):
        return self._post(POLL_PATH, ready=ready)

    def _result(self, identifier, **result):
        response = self._post(
            RESULT_PATH,
            request_id=identifier,
            **result,
        )

        record = response.get("request")

        if (
            not isinstance(record, dict)
            or request_id(record.get("id")) != identifier
            or record.get("status") != result["status"]
        ):
            raise WorkerError(
                "result_confirmation_missing"
            )

        return record

    def _finish(self, identifier, result):
        # Save the actual outcome before reporting it.
        # A lost HTTPS response cannot cause a rerun.
        self.state.save_journal({
            "request_id": identifier,
            "result": result,
        })

        self._result(identifier, **result)

        self.state.save_journal(None)

        return result["status"]

    def _heartbeat(self, identifier):
        try:
            response = self._poll(False)
            worker = response.get("worker") or {}

            return (
                response.get("request") is None
                and worker.get("active_request_id")
                    == identifier
            )

        except WorkerError:
            return False

    @contextmanager
    def _local_maintenance(self):
        if self.maintenance is not None:
            self.maintenance()

        try:
            yield

        finally:
            if self.maintenance is not None:
                self.maintenance()

    def run_once(self):
        with self.state.locked(), self._local_maintenance():
            journal = self.state.journal()
            ready = self.readiness() is True

            response = self._poll(
                ready and journal is None
            )

            worker = response.get("worker")

            if not isinstance(worker, dict):
                raise WorkerError("invalid_worker_response")

            active = worker.get("active_request_id")
            claimed = response.get("request")

            if active is not None:
                active = request_id(active)

            # Recover previously recorded outcomes without
            # running the backup a second time.
            if journal is not None:
                previous = request_id(
                    journal.get("request_id")
                )

                if claimed is not None:
                    raise WorkerError(
                        "unexpected_new_claim"
                    )

                if active is None:
                    self.state.save_journal(None)
                    return "reconciled"

                if active != previous:
                    raise WorkerError(
                        "worker_request_mismatch"
                    )

                saved = journal.get("result")

                if saved is not None:
                    return self._finish(
                        previous,
                        validate_result(saved),
                    )

                if not ready:
                    return "recovery_waiting"

                return self._finish(
                    previous,
                    unverified("worker_interrupted"),
                )

            if claimed is None:
                if active is None:
                    return "idle"

                # A claim response may have been lost.
                # Never automatically execute that request.
                if not ready:
                    return "recovery_waiting"

                return self._finish(
                    active,
                    unverified("claim_response_lost"),
                )

            if not isinstance(claimed, dict):
                raise WorkerError("invalid_claim")

            identifier = request_id(claimed.get("id"))

            if (
                not ready
                or active != identifier
                or claimed.get("status") != "accepted"
            ):
                raise WorkerError("invalid_claim")

            self.state.save_journal({
                "request_id": identifier,
                "result": None,
            })

            # Do not execute unless the server confirms
            # the transition to running.
            self._result(
                identifier,
                status="running",
            )

            try:
                result = validate_result(
                    self.runner(
                        identifier,
                        lambda: self._heartbeat(identifier),
                    )
                )

            except Exception:
                result = unverified(
                    "backup_runner_interrupted"
                )

            return self._finish(identifier, result)
