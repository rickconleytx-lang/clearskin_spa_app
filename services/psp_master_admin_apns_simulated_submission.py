"""LOCAL-ONLY simulated Master Admin APNs submission coordinator.

THIS MODULE NEVER CONTACTS APPLE.

Its purpose is to exercise the database delivery lifecycle before
implementing an actual APNs transport.

Two transaction phases are deliberately separate:

1. Lock account, alert and delivery, authorize, durably commit 'attempting'.
2. Reacquire account, alert and delivery locks, reauthorize, simulate outcome,
   and finalize before releasing the authorization locks.

A committed 'attempting' record must NEVER be claimed again.
If a process stops after phase 1, a future recovery process must
classify that attempt as uncertain, not retry it automatically.

'uncertain' also conservatively represents a simulated submission
aborted after a durable claim because authorization was withdrawn.
A future production design should consider a distinct 'cancelled'
terminal state for known-not-submitted attempts.

This module has no route, scheduler, Apple credentials, network
client, token decryption, or actual notification capability.
"""

import uuid

from services.psp_master_admin_apns_push_authorization import (
    select_push_authorized_apns_devices,
)

BUNDLE = "com.justpeachydata.PeachSuiteProMasterAdmin"


class APNsSimulationError(RuntimeError):
    """A simulated submission could not safely proceed."""


def _validate(delivery_id, api_environment,
              apns_environment, bundle_identifier,
              simulated_result, interrupt_after_claim):
    if type(delivery_id) is not int or delivery_id <= 0:
        raise APNsSimulationError("Invalid delivery identifier")

    if (
        api_environment != "local"
        or apns_environment != "development"
        or bundle_identifier != BUNDLE
    ):
        raise APNsSimulationError(
            "Simulation restricted to Local development"
        )

    if simulated_result not in (
        "accepted", "rejected", "timeout", "error"
    ):
        raise APNsSimulationError("Unsupported simulated outcome")

    if type(interrupt_after_claim) is not bool:
        raise APNsSimulationError(
            "Invalid interruption simulation flag"
        )


def _locked_delivery(cur, delivery_id):
    """Lock account, alert event and ledger in explicit order.

    The initial discovery query is not authorization.
    Ownership is revalidated after acquiring the row locks.

    Retain all locks until the caller commits or rolls back.
    """

    # Discover the persisted owner without taking row locks.
    cur.execute(
        """
        SELECT
            e.master_admin_user_id,
            l.master_admin_alert_event_id
        FROM public.master_admin_apns_deliveries l
        JOIN public.master_admin_alert_events e
          ON e.master_admin_alert_event_id =
             l.master_admin_alert_event_id
        WHERE l.master_admin_apns_delivery_id = %s
        """,
        (delivery_id,),
    )

    identity = cur.fetchone()

    if identity is None:
        return None

    if (
        not isinstance(identity, (tuple, list))
        or len(identity) != 2
        or type(identity[0]) is not int
        or identity[0] <= 0
        or type(identity[1]) is not int
        or identity[1] <= 0
    ):
        raise APNsSimulationError(
            "Unexpected delivery ownership"
        )

    owner_id, event_id = identity

    # Serialize delivery coordinators for this account.
    # This lock also conflicts with account security changes.
    cur.execute(
        """
        SELECT user_id
        FROM public.users
        WHERE user_id = %s
        FOR NO KEY UPDATE
        """,
        (owner_id,),
    )

    if cur.fetchone() != (owner_id,):
        return None

    # Lock the alert event before acquiring the ledger lock.
    cur.execute(
        """
        SELECT master_admin_user_id
        FROM public.master_admin_alert_events
        WHERE master_admin_alert_event_id = %s
        FOR UPDATE
        """,
        (event_id,),
    )

    event = cur.fetchone()

    if event is None:
        return None

    if event != (owner_id,):
        raise APNsSimulationError(
            "Delivery ownership changed during locking"
        )

    # The account and alert event are now locked.
    # Lock only the delivery ledger row in this query.
    cur.execute(
        """
        SELECT
            l.master_admin_apns_delivery_id,
            l.status,
            l.master_admin_apns_device_id,
            e.master_admin_user_id,
            e.alert_category,
            l.request_apns_id
        FROM public.master_admin_apns_deliveries l
        JOIN public.master_admin_alert_events e
          ON e.master_admin_alert_event_id =
             l.master_admin_alert_event_id
        WHERE l.master_admin_apns_delivery_id = %s
          AND l.master_admin_alert_event_id = %s
        FOR UPDATE OF l
        """,
        (delivery_id, event_id),
    )

    row = cur.fetchone()

    if row is None:
        return None

    if (
        not isinstance(row, (tuple, list))
        or len(row) != 6
        or type(row[0]) is not int
        or row[0] != delivery_id
        or type(row[2]) is not int
        or type(row[3]) is not int
        or row[3] != owner_id
        or type(row[4]) is not str
    ):
        raise APNsSimulationError(
            "Unexpected delivery record"
        )

    return row


def _authorized(cur, row, api_environment,
                apns_environment, bundle_identifier):
    candidates = select_push_authorized_apns_devices(
        cur=cur,
        user_id=row[3],
        alert_category=row[4],
        api_environment=api_environment,
        apns_environment=apns_environment,
        bundle_identifier=bundle_identifier,
    )

    if not isinstance(candidates, (tuple, list)):
        raise APNsSimulationError(
            "Unexpected authorization result"
        )

    return any(
        isinstance(candidate, dict)
        and type(candidate.get("device_id")) is int
        and candidate["device_id"] == row[2]
        for candidate in candidates
    )


def _update_one(cur, query, parameters):
    cur.execute(query, parameters)
    result = cur.fetchone()

    if result is None or result[0] is None:
        raise APNsSimulationError(
            "Delivery transition was not confirmed"
        )


def _simulated_submit(mode):
    """Deterministic data only. No socket, HTTP, or APNs client."""
    return {
        "accepted": ("accepted", None),
        "rejected": ("rejected", "SimulatedProviderRejection"),
        "timeout": ("uncertain", "SimulatedTimeout"),
        "error": ("uncertain", "SimulatedTransportError"),
    }[mode]


def _finalize(cur, delivery_id, request_id, state, reason):
    _update_one(
        cur,
        """
        UPDATE public.master_admin_apns_deliveries
        SET
            status = %s,
            provider_reason = %s,
            accepted_at = CASE
                WHEN %s = 'accepted' THEN NOW()
                ELSE NULL
            END,
            finalized_at = NOW(),
            updated_at = NOW()
        WHERE master_admin_apns_delivery_id = %s
          AND status = 'attempting'
          AND request_apns_id = %s
        RETURNING master_admin_apns_delivery_id
        """,
        (state, reason, state, delivery_id, request_id),
    )


def simulate_apns_submission(
    *,
    connection_factory,
    delivery_id,
    api_environment="local",
    apns_environment="development",
    bundle_identifier=BUNDLE,
    simulated_result="accepted",
    interrupt_after_claim=False,
):
    """Simulate one ledger attempt, never a real provider send.

    connection_factory must return a transaction-enabled
    PostgreSQL connection. It must not point to Production.

    Database and network failure after the first commit must
    never cause an automatic retry of the claimed delivery.
    """
    _validate(
        delivery_id,
        api_environment,
        apns_environment,
        bundle_identifier,
        simulated_result,
        interrupt_after_claim,
    )

    conn = connection_factory()

    try:
        if getattr(conn, "autocommit", None) is not False:
            raise APNsSimulationError(
                "Explicit PostgreSQL transactions required"
            )

        # PHASE 1: authorize and commit the single attempt claim.
        with conn.cursor() as cur:
            row = _locked_delivery(cur, delivery_id)

            if row is None:
                conn.rollback()
                return {"status": "not_found", "submitted": False}

            if row[1] != "pending":
                conn.rollback()
                return {"status": "not_pending", "submitted": False}

            allowed = _authorized(
                cur, row, api_environment,
                apns_environment, bundle_identifier,
            )

            if not allowed:
                _update_one(
                    cur,
                    """
                    UPDATE public.master_admin_apns_deliveries
                    SET
                        status = 'skipped',
                        finalized_at = NOW(),
                        updated_at = NOW()
                    WHERE master_admin_apns_delivery_id = %s
                      AND status = 'pending'
                    RETURNING master_admin_apns_delivery_id
                    """,
                    (delivery_id,),
                )
                conn.commit()
                return {"status": "skipped", "submitted": False}

            request_id = str(uuid.uuid4())

            _update_one(
                cur,
                """
                UPDATE public.master_admin_apns_deliveries
                SET
                    status = 'attempting',
                    attempt_count = 1,
                    request_apns_id = %s,
                    attempted_at = NOW(),
                    updated_at = NOW()
                WHERE master_admin_apns_delivery_id = %s
                  AND status = 'pending'
                RETURNING master_admin_apns_delivery_id
                """,
                (request_id, delivery_id),
            )

        # No provider simulation before the attempt is durable.
        conn.commit()

        if interrupt_after_claim:
            return {
                "status": "attempting",
                "submitted": False,
                "interrupted": True,
            }

        # PHASE 2: fresh authorization while holding all locks.
        with conn.cursor() as cur:
            current = _locked_delivery(cur, delivery_id)

            # A preference opt-out or stale-attempt recovery may
            # have finalized this exact claim between phases.
            # Never submit or modify an already terminal claim.
            if (
                current is not None
                and current[0] == row[0]
                and current[1] == "uncertain"
                and str(current[5]) == request_id
                and current[2:5] == row[2:5]
            ):
                conn.rollback()

                return {
                    "status": "uncertain",
                    "submitted": False,
                }

            if (
                current is None
                or current[1] != "attempting"
                or str(current[5]) != request_id
                or current[2:5] != row[2:5]
            ):
                raise APNsSimulationError(
                    "Claim changed before simulated submission"
                )

            still_allowed = _authorized(
                cur, current, api_environment,
                apns_environment, bundle_identifier,
            )

            if not still_allowed:
                # No simulation occurs. Conservative terminal state
                # avoids reusing an already committed attempt.
                _finalize(
                    cur, delivery_id, request_id,
                    "uncertain", "AuthorizationWithdrawn",
                )
                state = "uncertain"
                simulated = False

            else:
                state, reason = _simulated_submit(
                    simulated_result
                )

                _finalize(
                    cur, delivery_id, request_id,
                    state, reason,
                )
                simulated = True

        conn.commit()

        return {
            "status": state,
            "submitted": simulated,
        }

    except Exception:
        # A committed attempt remains 'attempting' if phase 2
        # fails. Never convert it back to pending or retry it.
        try:
            conn.rollback()
        except Exception:
            pass
        raise

    finally:
        conn.close()
