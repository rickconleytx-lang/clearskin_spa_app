"""Transactional Master Admin manual backup request service.

Callers must authenticate and authorize identities before calling
these functions. All mutations require a caller-managed database
transaction using a standard PostgreSQL cursor.
"""

import re
from uuid import UUID, uuid4


ACTIVE = ("pending", "accepted", "running")
TERMINAL = ("succeeded", "failed", "unverified")

REQUEST_COLUMNS = """
    id, idempotency_key, requested_by, request_source,
    requested_at, expires_at, status, claimed_by,
    claimed_at, started_at, finished_at,
    icloud_status, peachvault_status, failure_code
"""


class BackupRequestError(ValueError):
    pass


def _uuid(value):
    try:
        return str(UUID(str(value)))
    except (ValueError, TypeError, AttributeError):
        raise BackupRequestError("invalid_identifier") from None


def _text(value, maximum=128):
    if (
        not isinstance(value, str)
        or not value.strip()
        or len(value) > maximum
    ):
        raise BackupRequestError("invalid_text")
    return value.strip()


def _row(cur):
    row = cur.fetchone()
    if row is None:
        return None

    return dict(zip(
        [column[0] for column in cur.description],
        row,
    ))


def _lock(cur):
    # Serialize short request/worker state transactions.
    # Never hold this lock during actual backup execution.
    cur.execute(
        "SELECT pg_advisory_xact_lock(%s, %s)",
        (778201, 1),
    )


def _expire_pending(cur):
    cur.execute("""
        UPDATE master_admin_backup_requests
           SET status = 'expired',
               finished_at = clock_timestamp(),
               failure_code = 'request_expired'
         WHERE status = 'pending'
           AND expires_at <= clock_timestamp()
    """)
    return cur.rowcount


def create_backup_request(
    cur,
    *,
    requested_by,
    request_source,
    idempotency_key,
):
    requested_by = _text(requested_by)
    idempotency_key = _uuid(idempotency_key)

    if request_source not in ("web", "swift"):
        raise BackupRequestError("invalid_request_source")

    _lock(cur)
    _expire_pending(cur)

    cur.execute(
        f"""
        SELECT {REQUEST_COLUMNS}
          FROM master_admin_backup_requests
         WHERE requested_by = %s
           AND idempotency_key = %s
        """,
        (requested_by, idempotency_key),
    )

    existing = _row(cur)

    if existing is not None:
        if existing["request_source"] != request_source:
            raise BackupRequestError("idempotency_conflict")
        return existing, False

    cur.execute("""
        SELECT 1
          FROM master_admin_backup_requests
         WHERE status IN ('pending', 'accepted', 'running')
    """)

    if cur.fetchone() is not None:
        raise BackupRequestError("backup_request_active")

    request_id = str(uuid4())

    cur.execute(
        f"""
        WITH request_time AS (
            SELECT clock_timestamp() AS ts
        )
        INSERT INTO master_admin_backup_requests (
            id, idempotency_key, requested_by,
            request_source, requested_at, expires_at
        )
        SELECT %s, %s, %s, %s, ts,
               ts + INTERVAL '5 minutes'
          FROM request_time
        RETURNING {REQUEST_COLUMNS}
        """,
        (
            request_id,
            idempotency_key,
            requested_by,
            request_source,
        ),
    )

    return _row(cur), True


def _touch_worker(
    cur,
    worker_id,
    worker_version,
    sequence,
):
    worker_id = _text(worker_id)
    worker_version = _text(worker_version, 64)

    if (
        type(sequence) is not int
        or not 1 <= sequence <= 9223372036854775807
    ):
        raise BackupRequestError("invalid_sequence")

    cur.execute("""
        INSERT INTO master_admin_backup_worker_status (
            worker_id, last_seen_at, worker_status,
            worker_version, last_message_sequence
        )
        VALUES (
            %s, clock_timestamp(), 'idle', %s, %s
        )
        ON CONFLICT (worker_id) DO UPDATE
            SET last_seen_at = clock_timestamp(),
                worker_version = EXCLUDED.worker_version,
                last_message_sequence =
                    EXCLUDED.last_message_sequence
          WHERE master_admin_backup_worker_status
                    .last_message_sequence
                < EXCLUDED.last_message_sequence
        RETURNING active_request_id
    """, (worker_id, worker_version, sequence))

    row = cur.fetchone()

    if row is None:
        raise BackupRequestError("worker_message_replayed")

    return row[0]


def poll_backup_worker(
    cur,
    *,
    worker_id,
    worker_version,
    sequence,
    ready=True,
):
    worker_id = _text(worker_id)

    if type(ready) is not bool:
        raise BackupRequestError("invalid_worker_readiness")

    _lock(cur)
    _expire_pending(cur)

    active_id = _touch_worker(
        cur,
        worker_id,
        worker_version,
        sequence,
    )

    if active_id is not None:
        # Do not issue the same execution command again.
        return None

    cur.execute("""
        UPDATE master_admin_backup_worker_status
           SET worker_status = %s
         WHERE worker_id = %s
    """, ("idle" if ready else "busy", worker_id))

    if not ready:
        return None

    cur.execute(
        f"""
        UPDATE master_admin_backup_requests
           SET status = 'accepted',
               claimed_by = %s,
               claimed_at = clock_timestamp()
         WHERE status = 'pending'
           AND expires_at > clock_timestamp()
        RETURNING {REQUEST_COLUMNS}
        """,
        (worker_id,),
    )

    request = _row(cur)

    if request is None:
        return None

    cur.execute("""
        UPDATE master_admin_backup_worker_status
           SET worker_status = 'busy',
               active_request_id = %s
         WHERE worker_id = %s
    """, (str(request["id"]), worker_id))

    return request


def report_backup_execution(
    cur,
    *,
    worker_id,
    worker_version,
    sequence,
    request_id,
    status,
    icloud_status="unknown",
    peachvault_status="unknown",
    failure_code=None,
):
    worker_id = _text(worker_id)
    request_id = _uuid(request_id)

    if status not in ("running", *TERMINAL):
        raise BackupRequestError("invalid_execution_status")

    for value in (icloud_status, peachvault_status):
        if value not in ("unknown", "success", "failed"):
            raise BackupRequestError("invalid_destination_status")

    if failure_code is not None:
        if (
            not isinstance(failure_code, str)
            or not re.fullmatch(r"[a-z0-9_]{1,64}", failure_code)
        ):
            raise BackupRequestError("invalid_failure_code")

    if status == "running":
        if (
            icloud_status != "unknown"
            or peachvault_status != "unknown"
            or failure_code is not None
        ):
            raise BackupRequestError("invalid_running_result")

    if status == "succeeded":
        if (
            icloud_status != "success"
            or peachvault_status != "success"
            or failure_code is not None
        ):
            raise BackupRequestError("incomplete_backup_result")

    if status in ("failed", "unverified") and not failure_code:
        raise BackupRequestError("failure_code_required")

    _lock(cur)

    active_id = _touch_worker(
        cur,
        worker_id,
        worker_version,
        sequence,
    )

    if active_id is None or str(active_id) != request_id:
        raise BackupRequestError("worker_request_mismatch")

    cur.execute("""
        SELECT status
          FROM master_admin_backup_requests
         WHERE id = %s
           AND claimed_by = %s
    """, (request_id, worker_id))

    row = cur.fetchone()

    if row is None:
        raise BackupRequestError("request_not_found")

    current = row[0]

    allowed = {
        "accepted": ("running", "failed", "unverified"),
        "running": TERMINAL,
    }

    if status not in allowed.get(current, ()):
        raise BackupRequestError("invalid_status_transition")

    if status == "running":
        cur.execute(
            f"""
            UPDATE master_admin_backup_requests
               SET status = 'running',
                   started_at = clock_timestamp()
             WHERE id = %s
            RETURNING {REQUEST_COLUMNS}
            """,
            (request_id,),
        )
        return _row(cur)

    cur.execute(
        f"""
        UPDATE master_admin_backup_requests
           SET status = %s,
               finished_at = clock_timestamp(),
               icloud_status = %s,
               peachvault_status = %s,
               failure_code = %s
         WHERE id = %s
        RETURNING {REQUEST_COLUMNS}
        """,
        (
            status,
            icloud_status,
            peachvault_status,
            failure_code,
            request_id,
        ),
    )

    result = _row(cur)

    cur.execute("""
        UPDATE master_admin_backup_worker_status
           SET worker_status = 'idle',
               active_request_id = NULL
         WHERE worker_id = %s
    """, (worker_id,))

    return result


def read_backup_request_history(cur, *, limit=50):
    if type(limit) is not int or not 1 <= limit <= 200:
        raise BackupRequestError("invalid_history_limit")

    cur.execute(
        f"""
        SELECT {REQUEST_COLUMNS}
          FROM master_admin_backup_requests
         ORDER BY requested_at DESC, id DESC
         LIMIT %s
        """,
        (limit,),
    )

    columns = [column[0] for column in cur.description]

    return [
        dict(zip(columns, row))
        for row in cur.fetchall()
    ]
