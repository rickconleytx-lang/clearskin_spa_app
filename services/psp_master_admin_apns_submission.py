"""Protected single-attempt Master Admin APNs submission.

Explicit Local/development or enabled Live/production only.

The caller supplies a validated, worker-owned provider context
and a trusted transaction-enabled PostgreSQL connection factory.

No worker, scheduler or application route is started here.
"""

import os
import uuid

from services.psp_master_admin_apns_environment import configured_apns_scope

from services.psp_master_admin_apns_simulated_submission import (
    _locked_delivery as _lock_delivery_record,
)

from services.psp_master_admin_apns_push_authorization import (
    select_push_authorized_apns_devices,
)

from services.psp_master_admin_apns_test import (
    apns_test_enabled,
    select_test_authorized_devices,
    test_delivery_is_fresh,
)

from services.psp_master_admin_apns_tokens import (
    BUNDLE_IDENTIFIER,
)

from services.psp_master_admin_apns_transport import (
    APNsTransportError,
    KNOWN_REASONS,
    apns_transport_enabled,
)


class APNsSubmissionError(RuntimeError):
    """A protected delivery could not safely proceed."""


SAFE_REASONS = KNOWN_REASONS | {
    "HTTP400",
    "HTTP403",
    "HTTP404",
    "HTTP405",
    "HTTP410",
    "HTTP413",
    "HTTP429",
    "HTTP500",
    "HTTP503",
    "UnexpectedHTTPVersion",
    "ResponseIdentityMismatch",
    "UnexpectedProviderStatus",
    "ProviderTimeout",
    "ProviderTransportError",
}


def _locked_delivery(cur, delivery_id, scope):
    """Reject foreign scope/test records before any ledger mutation.

    The existing coordinator obtains account, event and ledger locks.
    Retain these and the device lock through claim or submission.
    """
    row = _lock_delivery_record(cur, delivery_id)
    if row is None:
        return None
    cur.execute(
        """
        SELECT d.master_admin_apns_device_id
        FROM public.master_admin_apns_devices d
        JOIN public.master_admin_apns_deliveries l
          ON l.master_admin_apns_device_id = d.master_admin_apns_device_id
        JOIN public.master_admin_alert_events e
          ON e.master_admin_alert_event_id = l.master_admin_alert_event_id
        WHERE l.master_admin_apns_delivery_id = %s
          AND d.master_admin_apns_device_id = %s
          AND d.master_admin_user_id = %s
          AND e.master_admin_user_id = d.master_admin_user_id
          AND d.api_environment = %s
          AND d.apns_environment = %s
          AND d.bundle_identifier = %s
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
              )
          )
        FOR UPDATE OF d
        """,
        (delivery_id, row[2], row[3], *scope, BUNDLE_IDENTIFIER),
    )
    return row if cur.fetchone() == (row[2],) else None


def _candidate(cur, row, scope):
    if row[4] == "push_test":
        candidates = select_test_authorized_devices(
            cur=cur,
            user_id=row[3],
            api_environment=scope[0],
            apns_environment=scope[1],
            bundle_identifier=BUNDLE_IDENTIFIER,
        )
    else:
        candidates = select_push_authorized_apns_devices(
            cur=cur,
            user_id=row[3],
            alert_category=row[4],
            api_environment=scope[0],
            apns_environment=scope[1],
            bundle_identifier=BUNDLE_IDENTIFIER,
        )

    if not isinstance(candidates, (list, tuple)):
        raise APNsSubmissionError(
            "Invalid authorization result"
        )

    matches = []

    for candidate in candidates:
        if (
            not isinstance(candidate, dict)
            or type(candidate.get("device_id")) is not int
        ):
            raise APNsSubmissionError(
                "Invalid device authorization record"
            )

        if candidate["device_id"] == row[2]:
            matches.append(candidate)

    if len(matches) > 1:
        raise APNsSubmissionError(
            "Ambiguous device authorization"
        )

    if not matches:
        return None

    candidate = matches[0]

    if (
        candidate.get("api_environment") != scope[0]
        or candidate.get("apns_environment") != scope[1]
        or candidate.get("bundle_identifier")
            != BUNDLE_IDENTIFIER
    ):
        raise APNsSubmissionError(
            "Device authorization context mismatch"
        )

    return candidate


def _transition(cur, sql, params, delivery_id):
    cur.execute(sql, params)

    if cur.fetchone() != (delivery_id,):
        raise APNsSubmissionError(
            "Delivery transition not confirmed"
        )


def _skip(cur, delivery_id):
    _transition(
        cur,
        """
        UPDATE public.master_admin_apns_deliveries
        SET status = 'skipped',
            provider_reason = 'AuthorizationWithdrawn',
            finalized_at = clock_timestamp(),
            updated_at = clock_timestamp()
        WHERE master_admin_apns_delivery_id = %s
          AND status = 'pending'
        RETURNING master_admin_apns_delivery_id
        """,
        (delivery_id,),
        delivery_id,
    )


def _skip_expired_test(cur, delivery_id):
    _transition(
        cur,
        """
        UPDATE public.master_admin_apns_deliveries
        SET status = 'skipped',
            provider_reason = 'TestExpired',
            finalized_at = clock_timestamp(),
            updated_at = clock_timestamp()
        WHERE master_admin_apns_delivery_id = %s
          AND status = 'pending'
          AND attempt_count = 0
        RETURNING master_admin_apns_delivery_id
        """,
        (delivery_id,),
        delivery_id,
    )


def _claim(cur, delivery_id, request_id):
    _transition(
        cur,
        """
        UPDATE public.master_admin_apns_deliveries
        SET status = 'attempting',
            attempt_count = 1,
            request_apns_id = %s,
            attempted_at = clock_timestamp(),
            updated_at = clock_timestamp()
        WHERE master_admin_apns_delivery_id = %s
          AND status = 'pending'
        RETURNING master_admin_apns_delivery_id
        """,
        (request_id, delivery_id),
        delivery_id,
    )


def _finalize(cur, delivery_id, request_id, state, reason):
    _transition(
        cur,
        """
        UPDATE public.master_admin_apns_deliveries
        SET status = %s,
            provider_reason = %s,
            accepted_at = CASE
                WHEN %s = 'accepted' THEN clock_timestamp()
                ELSE NULL
            END,
            finalized_at = clock_timestamp(),
            updated_at = clock_timestamp()
        WHERE master_admin_apns_delivery_id = %s
          AND status = 'attempting'
          AND request_apns_id = %s
        RETURNING master_admin_apns_delivery_id
        """,
        (
            state, reason, state,
            delivery_id, request_id,
        ),
        delivery_id,
    )


def _revoke_inactive_device(cur, row, scope):
    """Revoke only the locked registration used for submission.

    Preserve other devices, account preferences and alert history.
    Caller retains the account and device authorization locks
    until the transaction commits or rolls back.
    """

    device_id = row[2]
    user_id = row[3]

    _transition(
        cur,
        """
        UPDATE public.master_admin_apns_devices
        SET push_enabled = FALSE,
            revoked_at = clock_timestamp(),
            revoked_reason = 'apns_token_inactive',
            updated_at = clock_timestamp()
        WHERE master_admin_apns_device_id = %s
          AND master_admin_user_id = %s
          AND api_environment = %s
          AND apns_environment = %s
          AND bundle_identifier = %s
          AND push_enabled = TRUE
          AND revoked_at IS NULL
        RETURNING master_admin_apns_device_id
        """,
        (device_id, user_id, *scope, BUNDLE_IDENTIFIER),
        device_id,
    )

    # The current rejection has already been finalized.
    # Cancel only this registration's other nonterminal
    # deliveries, never another device's delivery records.
    cur.execute(
        """
        UPDATE public.master_admin_apns_deliveries
        SET status = CASE
                WHEN status = 'pending' THEN 'skipped'
                ELSE 'uncertain'
            END,
            provider_reason = 'ProviderDeviceRevoked',
            finalized_at = clock_timestamp(),
            updated_at = clock_timestamp()
        WHERE master_admin_apns_device_id = %s
          AND status IN ('pending', 'attempting')
        """,
        (device_id,),
    )


def _safe_outcome(result):
    if (
        not isinstance(result, tuple)
        or len(result) != 2
    ):
        return "uncertain", "InvalidProviderOutcome"

    state, reason = result

    if state == "accepted" and reason is None:
        return state, reason

    if (
        state in ("rejected", "uncertain")
        and type(reason) is str
        and reason in SAFE_REASONS
    ):
        return state, reason

    return "uncertain", "InvalidProviderOutcome"


def targeted_test_enabled():
    """Require explicit test execution and disabled general processing."""

    return (
        configured_apns_scope() is not None
        and apns_test_enabled()
        and apns_transport_enabled()
        and os.environ.get(
            "PSP_APNS_ENQUEUE_ENABLED", ""
        ).strip() == "0"
        and os.environ.get(
            "PSP_APNS_WORKER_ENABLED", ""
        ).strip() == "0"
    )


def _valid_test_target(target):
    """Validate expected owner, notification and device identifiers."""

    return (
        type(target) is tuple
        and len(target) == 3
        and type(target[0]) is int
        and 0 < target[0] <= 2147483647
        and all(
            type(value) is int
            and 0 < value <= 9223372036854775807
            for value in target[1:]
        )
    )


def _matches_test_target(cur, row, target):
    """Check exact dedicated identity after existing locks are acquired."""

    owner_id, notification_id, device_id = target

    if (
        row[3] != owner_id
        or row[2] != device_id
        or row[4] != "push_test"
    ):
        return False

    cur.execute(
        """
        SELECT l.master_admin_alert_event_id
        FROM public.master_admin_apns_deliveries l
        JOIN public.master_admin_alert_events e
          ON e.master_admin_alert_event_id =
             l.master_admin_alert_event_id
        WHERE l.master_admin_apns_delivery_id = %s
          AND l.master_admin_alert_event_id = %s
          AND l.master_admin_apns_device_id = %s
          AND e.master_admin_user_id = %s
          AND e.alert_category = 'push_test'
          AND e.source_related_type =
              'master_admin_apns_push_test'
        """,
        (row[0], notification_id, device_id, owner_id),
    )

    identity = cur.fetchone()

    return (
        isinstance(identity, tuple)
        and len(identity) == 1
        and type(identity[0]) is int
        and identity[0] == notification_id
    )


def submit_apns_delivery(
    *,
    connection_factory,
    provider,
    delivery_id,
    test_target=None,
):
    """Claim once, reauthorize, submit and finalize.

    submitted=True means the transport was invoked.
    It is not proof of receipt by Apple or the iPhone.

    Any committed attempt survives an exception and must
    never be automatically retried.

    When test_target is supplied, it must contain the expected
    owner, notification and device IDs. Operational deliveries
    are excluded before any claim or provider submission.
    """

    if (
        test_target is not None
        and not _valid_test_target(test_target)
    ):
        raise APNsSubmissionError(
            "Invalid targeted test identity"
        )

    scope = configured_apns_scope()
    if scope is None or not apns_transport_enabled():
        return {
            "status": "disabled",
            "submitted": False,
        }

    if (
        type(delivery_id) is not int
        or not 0 < delivery_id <= 9223372036854775807
        or not callable(connection_factory)
        or not callable(
            getattr(
                getattr(provider, "vault", None),
                "reveal", None,
            )
        )
        or not callable(
            getattr(
                getattr(provider, "transport", None),
                "submit", None,
            )
        )
    ):
        raise APNsSubmissionError(
            "Invalid protected submission request"
        )

    if (
        test_target is not None
        and not targeted_test_enabled()
    ):
        return {
            "status": "disabled",
            "submitted": False,
        }

    conn = None

    try:
        conn = connection_factory()

        if getattr(conn, "autocommit", None) is not False:
            raise APNsSubmissionError(
                "Explicit PostgreSQL transaction required"
            )

        # PHASE 1: durably claim exactly one attempt.
        with conn.cursor() as cur:

            row = _locked_delivery(cur, delivery_id, scope)

            if row is None:
                conn.rollback()

                return {
                    "status": "not_found",
                    "submitted": False,
                }

            if test_target is not None:
                if not _matches_test_target(
                    cur, row, test_target
                ):
                    conn.rollback()
                    return {
                        "status": "not_found",
                        "submitted": False,
                    }

                if (
                    not targeted_test_enabled()
                    or configured_apns_scope() != scope
                ):
                    conn.rollback()
                    return {
                        "status": "disabled",
                        "submitted": False,
                    }

            if row[1] != "pending":
                conn.rollback()

                return {
                    "status": "not_pending",
                    "submitted": False,
                }

            if (
                row[4] == "push_test"
                and not test_delivery_is_fresh(
                    cur=cur,
                    delivery_id=delivery_id,
                )
            ):
                _skip_expired_test(cur, delivery_id)
                conn.commit()
                return {
                    "status": "skipped",
                    "submitted": False,
                }

            if _candidate(cur, row, scope) is None:
                _skip(cur, delivery_id)
                conn.commit()

                return {
                    "status": "skipped",
                    "submitted": False,
                }

            if test_target is not None and (
                not targeted_test_enabled()
                or configured_apns_scope() != scope
            ):
                conn.rollback()
                return {
                    "status": "disabled",
                    "submitted": False,
                }

            request_id = str(uuid.uuid4())

            _claim(cur, delivery_id, request_id)

        conn.commit()

        # PHASE 2: obtain fresh authorization under locks.
        with conn.cursor() as cur:

            current = _locked_delivery(cur, delivery_id, scope)

            if (
                current is None
                or current[0] != row[0]
                or current[2:5] != row[2:5]
                or str(current[5]) != request_id
            ):
                raise APNsSubmissionError(
                    "Protected delivery claim changed"
                )

            if (
                test_target is not None
                and not _matches_test_target(
                    cur, current, test_target
                )
            ):
                raise APNsSubmissionError(
                    "Protected targeted test identity changed"
                )

            if current[1] == "uncertain":
                conn.rollback()

                return {
                    "status": "uncertain",
                    "submitted": False,
                }

            if current[1] != "attempting":
                raise APNsSubmissionError(
                    "Protected delivery claim unavailable"
                )

            submitted = False

            if (not apns_transport_enabled()
                    or configured_apns_scope() != scope):
                state = "uncertain"
                reason = "TransportDisabled"

            elif (
                test_target is not None
                and not targeted_test_enabled()
            ):
                state = "uncertain"
                reason = "AuthorizationWithdrawn"

            else:
                candidate = _candidate(cur, current, scope)

                if candidate is None:
                    state = "uncertain"
                    reason = "AuthorizationWithdrawn"

                elif (
                    current[4] == "push_test"
                    and not test_delivery_is_fresh(
                        cur=cur,
                        delivery_id=delivery_id,
                    )
                ):
                    state = "uncertain"
                    reason = "TestExpired"

                else:
                    try:
                        raw_token = provider.vault.reveal(
                            device_token_ciphertext=(
                                candidate["device_token_ciphertext"]
                            ),
                            device_token_hmac=(
                                candidate["device_token_hmac"]
                            ),
                            installation_id=(
                                candidate["installation_id"]
                            ),
                            api_environment=scope[0],
                            apns_environment=scope[1],
                        )

                    except Exception:
                        state = "uncertain"
                        reason = "TokenVerificationFailed"

                    else:
                        # Retain all authorization locks until
                        # the submission outcome is finalized.
                        try:
                            # Token verification may consume time.
                            # Recheck targeted execution authorization
                            # and expiration before invoking transport.
                            if test_target is not None and (
                                not targeted_test_enabled()
                                or configured_apns_scope() != scope
                            ):
                                state = "uncertain"
                                reason = "AuthorizationWithdrawn"

                            elif (
                                current[4] == "push_test"
                                and not test_delivery_is_fresh(
                                    cur=cur,
                                    delivery_id=delivery_id,
                                )
                            ):
                                state = "uncertain"
                                reason = "TestExpired"

                            else:
                                try:
                                    submitted = True

                                    result = provider.transport.submit(
                                        device_token=raw_token,
                                        request_id=request_id,
                                    )

                                    state, reason = _safe_outcome(result)

                                except APNsTransportError:
                                    submitted = False
                                    state = "uncertain"
                                    reason = "TransportPreparationFailed"

                                except Exception:
                                    state = "uncertain"
                                    reason = "ProviderTransportError"

                        finally:
                            del raw_token

            _finalize(
                cur,
                delivery_id,
                request_id,
                state,
                reason,
            )

            if (
                submitted
                and state == "rejected"
                and reason in {
                    "Unregistered", "ExpiredToken"
                }
            ):
                _revoke_inactive_device(cur, current, scope)

        conn.commit()

        return {
            "status": state,
            "submitted": submitted,
        }

    except Exception:
        if conn is not None:
            try:
                conn.rollback()
            except Exception:
                pass

        # Do not expose underlying SQL, device tokens,
        # credentials or provider responses.
        raise APNsSubmissionError(
            "Protected APNs submission failed"
        ) from None

    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
