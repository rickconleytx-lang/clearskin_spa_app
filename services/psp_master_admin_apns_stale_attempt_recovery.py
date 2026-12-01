"""Recovery for stale Master Admin APNs delivery attempts.

This module never sends notifications or retries delivery.

A previously committed 'attempting' record may represent:
- a process interrupted before submission,
- a request sent to Apple with an unknown outcome,
- a provider response whose final database commit failed.

Recovery must NOT guess which event occurred.

After a conservative age threshold, the record becomes
terminal 'uncertain', never 'pending'.

FOR UPDATE SKIP LOCKED protects attempts currently being
processed in another PostgreSQL transaction.

The caller owns transaction commit/rollback and must roll back
on any exception.

This module has no scheduler, Flask route, network transport,
Apple credentials, or notification-delivery capability.
"""


class APNsStaleAttemptRecoveryError(ValueError):
    """Invalid or unsafe stale-attempt recovery operation."""


MIN_STALE_SECONDS = 300
MAX_STALE_SECONDS = 86400
MAX_BATCH_SIZE = 100


def reconcile_stale_apns_attempts(
    *,
    cur,
    stale_after_seconds=900,
    batch_size=100,
):
    """Mark old, unlocked attempts uncertain without retrying them.

    Operates in the caller's explicit PostgreSQL transaction.

    Rows actively locked by an in-progress submission are skipped.
    Recovery does not reclaim or resubmit those rows.

    A successful return is not durable until the caller commits.
    Never commit a failed or partially validated recovery operation.

    Returns a sorted list of delivery IDs changed to uncertain.
    """
    if (
        cur is None
        or not callable(getattr(cur, "execute", None))
        or not callable(getattr(cur, "fetchall", None))
    ):
        raise APNsStaleAttemptRecoveryError(
            "A valid PostgreSQL cursor is required"
        )

    connection = getattr(cur, "connection", None)

    if getattr(connection, "autocommit", None) is not False:
        raise APNsStaleAttemptRecoveryError(
            "Explicit database transaction is required"
        )

    if (
        type(stale_after_seconds) is not int
        or not (
            MIN_STALE_SECONDS
            <= stale_after_seconds
            <= MAX_STALE_SECONDS
        )
    ):
        raise APNsStaleAttemptRecoveryError(
            "Invalid APNs stale-attempt age threshold"
        )

    if (
        type(batch_size) is not int
        or not 1 <= batch_size <= MAX_BATCH_SIZE
    ):
        raise APNsStaleAttemptRecoveryError(
            "Invalid APNs recovery batch size"
        )

    # Only committed, single-attempt records are candidates.
    #
    # SKIP LOCKED avoids interfering with an active sender that
    # holds the delivery row lock during protected submission.
    #
    # SQL parameters control age and batch size; they cannot
    # change the statement or its status restrictions.
    cur.execute(
        """
        WITH stale AS (
            SELECT
                master_admin_apns_delivery_id
            FROM public.master_admin_apns_deliveries
            WHERE status = 'attempting'
              AND attempt_count = 1
              AND request_apns_id IS NOT NULL
              AND attempted_at IS NOT NULL
              AND attempted_at <= (
                  statement_timestamp()
                  - (%s * INTERVAL '1 second')
              )
            ORDER BY
                attempted_at,
                master_admin_apns_delivery_id
            LIMIT %s
            FOR UPDATE SKIP LOCKED
        )
        UPDATE public.master_admin_apns_deliveries AS d
        SET
            status = 'uncertain',
            provider_reason = 'AttemptStale',
            finalized_at = clock_timestamp(),
            updated_at = clock_timestamp()
        FROM stale
        WHERE d.master_admin_apns_delivery_id =
              stale.master_admin_apns_delivery_id
          AND d.status = 'attempting'
          AND d.attempt_count = 1
        RETURNING d.master_admin_apns_delivery_id
        """,
        (stale_after_seconds, batch_size),
    )

    rows = cur.fetchall()

    if not isinstance(rows, (list, tuple)):
        raise APNsStaleAttemptRecoveryError(
            "Unexpected recovery result shape"
        )

    identifiers = []

    for row in rows:
        if (
            not isinstance(row, (tuple, list))
            or len(row) != 1
            or type(row[0]) is not int
            or row[0] <= 0
        ):
            raise APNsStaleAttemptRecoveryError(
                "Unexpected APNs delivery identifier"
            )

        identifiers.append(row[0])

    if (
        len(identifiers) > batch_size
        or len(identifiers) != len(set(identifiers))
    ):
        raise APNsStaleAttemptRecoveryError(
            "Invalid APNs recovery result count"
        )

    return sorted(identifiers)
