"""Bounded, manually invoked Master Admin APNs worker.

Explicit Local/development or enabled Live/production only.

No automatic scheduling, Flask application initialization,
credential-file loading or background thread creation.

The caller supplies the trusted database connection factory.
"""

import os

from services.psp_master_admin_apns_environment import configured_apns_scope

from contextlib import closing

from services.psp_master_admin_apns_provider_config import (
    load_apns_provider_context,
)

from services.psp_master_admin_apns_test import (
    TEST_EXPIRATION_SECONDS,
    apns_test_enabled,
)

from services.psp_master_admin_apns_submission import (
    submit_apns_delivery,
)

from services.psp_master_admin_apns_tokens import (
    BUNDLE_IDENTIFIER,
)

from services.psp_master_admin_apns_transport import (
    apns_transport_enabled,
)


MAX_BATCH_SIZE = 20
STALE_AFTER_SECONDS = 900

OUTCOMES = (
    "accepted",
    "rejected",
    "uncertain",
    "skipped",
    "not_pending",
    "not_found",
)


class APNsWorkerError(RuntimeError):
    """Controlled APNs worker operation failed."""


def apns_worker_enabled():
    return (
        apns_transport_enabled()
        and os.environ.get(
            "PSP_APNS_WORKER_ENABLED", ""
        ).strip() == "1"
    )


def _validate_ids(rows, limit):
    if (
        not isinstance(rows, (list, tuple))
        or len(rows) > limit
    ):
        raise APNsWorkerError(
            "Unexpected delivery selection result"
        )

    identifiers = []

    for row in rows:
        if (
            not isinstance(row, (list, tuple))
            or len(row) != 1
            or type(row[0]) is not int
            or not 0 < row[0] <= 9223372036854775807
        ):
            raise APNsWorkerError(
                "Invalid delivery identifier"
            )

        identifiers.append(row[0])

    if len(set(identifiers)) != len(identifiers):
        raise APNsWorkerError(
            "Duplicate delivery identifier"
        )

    return identifiers


def _recover_scoped_attempts(cur, batch_size, scope):
    """Reconcile only stale attempts in the selected scope.

    Unlike general ledger recovery, this worker must never
    modify attempts associated with another environment.
    """

    cur.execute(
        """
        WITH stale AS (
            SELECT l.master_admin_apns_delivery_id
            FROM public.master_admin_apns_deliveries l
            JOIN public.master_admin_apns_devices d
              ON d.master_admin_apns_device_id =
                 l.master_admin_apns_device_id
            WHERE l.status = 'attempting'
              AND l.attempt_count = 1
              AND l.request_apns_id IS NOT NULL
              AND l.attempted_at <= (
                  statement_timestamp()
                  - (%s * INTERVAL '1 second')
              )
              AND d.api_environment = %s
              AND d.apns_environment = %s
              AND d.bundle_identifier = %s
            ORDER BY l.attempted_at,
                     l.master_admin_apns_delivery_id
            LIMIT %s
            FOR UPDATE OF l SKIP LOCKED
        )
        UPDATE public.master_admin_apns_deliveries l
        SET status = 'uncertain',
            provider_reason = 'AttemptStale',
            finalized_at = clock_timestamp(),
            updated_at = clock_timestamp()
        FROM stale
        WHERE l.master_admin_apns_delivery_id =
              stale.master_admin_apns_delivery_id
          AND l.status = 'attempting'
        RETURNING l.master_admin_apns_delivery_id
        """,
        (
            STALE_AFTER_SECONDS,
            *scope,
            BUNDLE_IDENTIFIER,
            batch_size,
        ),
    )

    return _validate_ids(
        cur.fetchall(),
        batch_size,
    )


def _select_pending(cur, batch_size, scope):
    """Select candidates without claiming or locking deliveries.

    The protected submission coordinator performs the actual
    claim and fresh authorization in separate transactions.
    """

    cur.execute(
        """
        SELECT l.master_admin_apns_delivery_id
        FROM public.master_admin_apns_deliveries l
        JOIN public.master_admin_apns_devices d
          ON d.master_admin_apns_device_id =
             l.master_admin_apns_device_id
        JOIN public.master_admin_alert_events e
          ON e.master_admin_alert_event_id =
             l.master_admin_alert_event_id
        WHERE l.status = 'pending'
          AND l.attempt_count = 0
          AND d.api_environment = %s
          AND d.apns_environment = %s
          AND d.bundle_identifier = %s
          AND e.master_admin_user_id =
              d.master_admin_user_id
          AND (
              (
                  e.alert_category <> 'push_test'
                  AND RIGHT(
                      COALESCE(e.source_related_type, ''), 5
                  ) <> '_test'
              )
              OR (
                  e.alert_category = 'push_test'
                  AND e.source_related_type =
                      'master_admin_apns_push_test'
                  AND (
                      %s
                      OR e.reserved_at <=
                          clock_timestamp()
                          - (%s * INTERVAL '1 second')
                  )
              )
          )
        ORDER BY l.created_at,
                 l.master_admin_apns_delivery_id
        LIMIT %s
        """,
        (
            *scope,
            BUNDLE_IDENTIFIER,
            apns_test_enabled(),
            TEST_EXPIRATION_SECONDS,
            batch_size,
        ),
    )

    return _validate_ids(
        cur.fetchall(),
        batch_size,
    )


def _prepare_batch(connection_factory, batch_size):
    scope = configured_apns_scope()
    if scope is None:
        raise APNsWorkerError("Invalid APNs worker environment")
    with closing(connection_factory()) as conn:

        if getattr(conn, "autocommit", None) is not False:
            raise APNsWorkerError(
                "Explicit database transaction required"
            )

        try:
            with conn.cursor() as cur:
                recovered = _recover_scoped_attempts(
                    cur, batch_size, scope
                )

                pending = _select_pending(
                    cur, batch_size, scope
                )

            conn.commit()

            return recovered, pending

        except Exception:
            conn.rollback()
            raise


def run_apns_delivery_batch(
    *,
    connection_factory,
    batch_size=20,
):
    """Execute at most one bounded delivery batch.

    Stop after any rejected or uncertain provider outcome.
    Never retry a committed delivery attempt.
    """

    summary = {
        "status": "disabled",
        "reconciled": 0,
        "selected": 0,
        "processed": 0,
        "outcomes": {
            state: 0 for state in OUTCOMES
        },
        "stop_reason": None,
    }

    if not apns_worker_enabled():
        return summary

    if (
        not callable(connection_factory)
        or type(batch_size) is not int
        or not 1 <= batch_size <= MAX_BATCH_SIZE
    ):
        raise APNsWorkerError(
            "Invalid APNs worker configuration"
        )

    try:
        provider = load_apns_provider_context()

        if provider is None:
            return summary

        with provider:

            if not apns_worker_enabled():
                return summary

            recovered, pending = _prepare_batch(
                connection_factory,
                batch_size,
            )

            summary["reconciled"] = len(recovered)
            summary["selected"] = len(pending)
            summary["status"] = "complete"

            for delivery_id in pending:

                if not apns_worker_enabled():
                    summary["status"] = "stopped"
                    summary["stop_reason"] = "worker_disabled"
                    break

                try:
                    result = submit_apns_delivery(
                        connection_factory=connection_factory,
                        provider=provider,
                        delivery_id=delivery_id,
                    )

                except Exception:
                    summary["status"] = "stopped"
                    summary["stop_reason"] = "submission_failed"
                    break

                if not isinstance(result, dict):
                    summary["status"] = "stopped"
                    summary["stop_reason"] = "invalid_outcome"
                    break

                state = result.get("status")
                submitted = result.get("submitted")

                if state == "disabled" and submitted is False:
                    summary["status"] = "stopped"
                    summary["stop_reason"] = "transport_disabled"
                    break

                if (
                    type(state) is not str
                    or state not in OUTCOMES
                    or type(submitted) is not bool
                    or (
                        state in (
                            "skipped",
                            "not_pending",
                            "not_found",
                        )
                        and submitted
                    )
                    or (
                        state in ("accepted", "rejected")
                        and not submitted
                    )
                ):
                    summary["status"] = "stopped"
                    summary["stop_reason"] = "invalid_outcome"
                    break

                summary["processed"] += 1
                summary["outcomes"][state] += 1

                # Deliberately conservative initial policy:
                # any rejection or uncertain outcome stops
                # further submissions in this invocation.
                if state in ("rejected", "uncertain"):
                    summary["status"] = "stopped"
                    summary["stop_reason"] = state
                    break

        return summary

    except Exception:
        raise APNsWorkerError(
            "Controlled APNs batch failed"
        ) from None
