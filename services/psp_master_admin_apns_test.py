"""Dedicated, explicitly requested Master Admin APNs tests.

No network transport, provider credentials, operational alert
classification, Email/SMS delivery, or transaction completion.

The caller owns the database transaction.
"""

import hashlib
import os

from services.psp_master_admin_apns_environment import (
    configured_apns_scope,
)

from services.psp_master_admin_apns_delivery_eligibility import (
    lock_apns_delivery_account,
    select_eligible_apns_devices,
)

from services.psp_master_admin_apns_tokens import (
    BUNDLE_IDENTIFIER,
    normalize_installation_id,
)

from services.psp_master_admin_session_authorization import (
    lock_authorized_session,
)


TEST_CATEGORY = "push_test"
TEST_SOURCE = "master_admin_apns_push_test"
TEST_TITLE = "Peach Suite Pro Test Notification"

TEST_MESSAGE = (
    "You requested a test push notification from the "
    "Peach Suite Pro Master Admin application. "
    "This is a test only. No operational issue "
    "has been reported."
)

TEST_COOLDOWN_SECONDS = 60
TEST_EXPIRATION_SECONDS = 300


class APNsTestError(ValueError):
    """Invalid or unsafe APNs test request."""


def apns_test_enabled():
    return (
        configured_apns_scope() is not None
        and os.environ.get(
            "PSP_APNS_TEST_ENABLED", ""
        ).strip() == "1"
    )


def _positive_identifier(value):
    return (
        type(value) is int
        and 0 < value <= 9223372036854775807
    )


def select_test_authorized_devices(
    *,
    cur,
    user_id,
    api_environment,
    apns_environment,
    bundle_identifier,
):
    """Authorize explicitly requested tests.

    Account push consent remains mandatory.
    Operational category preferences are not changed
    or used to disguise a test as an operational alert.

    Retain all authorization locks through submission.
    """

    if (
        not _positive_identifier(user_id)
        or user_id > 2147483647
        or configured_apns_scope() != (
            api_environment, apns_environment
        )
        or bundle_identifier != BUNDLE_IDENTIFIER
    ):
        raise APNsTestError(
            "Invalid test authorization context"
        )

    if not apns_test_enabled():
        return []

    if not lock_apns_delivery_account(
        cur=cur, user_id=user_id
    ):
        return []

    cur.execute(
        """
        SELECT push_alerts_enabled
        FROM public.master_admin_notification_settings
        WHERE user_id = %s
        FOR SHARE
        """,
        (user_id,),
    )

    if cur.fetchone() != (True,):
        return []

    return select_eligible_apns_devices(
        cur=cur,
        user_id=user_id,
        api_environment=api_environment,
        apns_environment=apns_environment,
        bundle_identifier=bundle_identifier,
    )


def test_delivery_is_fresh(*, cur, delivery_id):
    """Check test age using the authoritative database clock.

    Caller must retain protected delivery authorization locks.
    Missing or malformed results never authorize transmission.
    """

    if not _positive_identifier(delivery_id):
        raise APNsTestError(
            "Invalid test delivery identifier"
        )

    cur.execute(
        """
        SELECT EXISTS (
            SELECT 1
            FROM public.master_admin_apns_deliveries l
            JOIN public.master_admin_alert_events e
              ON e.master_admin_alert_event_id =
                 l.master_admin_alert_event_id
            WHERE l.master_admin_apns_delivery_id = %s
              AND e.alert_category = %s
              AND e.source_related_type = %s
              AND e.reserved_at >
                  clock_timestamp()
                  - (%s * INTERVAL '1 second')
        )
        """,
        (
            delivery_id,
            TEST_CATEGORY,
            TEST_SOURCE,
            TEST_EXPIRATION_SECONDS,
        ),
    )

    result = cur.fetchone()

    return (
        isinstance(result, tuple)
        and len(result) == 1
        and result[0] is True
    )


def expire_pending_tests(*, cur, user_id, scope):
    """Finalize expired, never-attempted tests.

    Caller retains the exclusive account lock.
    Preserve all history and terminal delivery records.
    """

    cur.execute(
        """
        UPDATE public.master_admin_apns_deliveries l
        SET status = 'skipped',
            provider_reason = 'TestExpired',
            finalized_at = clock_timestamp(),
            updated_at = clock_timestamp()
        FROM public.master_admin_alert_events e,
             public.master_admin_apns_devices d
        WHERE l.master_admin_alert_event_id =
              e.master_admin_alert_event_id
          AND l.master_admin_apns_device_id =
              d.master_admin_apns_device_id
          AND e.master_admin_user_id = %s
          AND d.master_admin_user_id =
              e.master_admin_user_id
          AND d.api_environment = %s
          AND d.apns_environment = %s
          AND d.bundle_identifier = %s
          AND e.alert_category = %s
          AND e.source_related_type = %s
          AND l.status = 'pending'
          AND l.attempt_count = 0
          AND e.reserved_at <=
              clock_timestamp()
              - (%s * INTERVAL '1 second')
        """,
        (
            user_id,
            *scope,
            BUNDLE_IDENTIFIER,
            TEST_CATEGORY,
            TEST_SOURCE,
            TEST_EXPIRATION_SECONDS,
        ),
    )


def reserve_apns_test(
    *,
    cur,
    user_id,
    session_id,
    inactivity_minutes,
    installation_id,
    request_id,
):
    """Reserve one test event and exactly one device delivery.

    A stable request UUID prevents duplicate reservations.
    An exclusive account lock serializes cooldown checks.
    Only the current authenticated session's installation
    may be selected.

    No commit or network request occurs here.
    """

    if not apns_test_enabled():
        return {"status": "disabled"}

    if (
        not _positive_identifier(user_id)
        or user_id > 2147483647
        or not _positive_identifier(session_id)
        or type(inactivity_minutes) is not int
        or inactivity_minutes <= 0
    ):
        raise APNsTestError(
            "Invalid test request identity"
        )

    installation = normalize_installation_id(
        installation_id
    )

    request_uuid = normalize_installation_id(
        request_id
    )

    scope = configured_apns_scope()

    if scope is None:
        return {"status": "disabled"}

    if not lock_authorized_session(
        cur=cur,
        user_id=user_id,
        session_id=session_id,
        inactivity_minutes=inactivity_minutes,
        account_write=True,
    ):
        return {"status": "session_invalid"}

    candidates = select_test_authorized_devices(
        cur=cur,
        user_id=user_id,
        api_environment=scope[0],
        apns_environment=scope[1],
        bundle_identifier=BUNDLE_IDENTIFIER,
    )

    if not isinstance(candidates, (tuple, list)):
        raise APNsTestError(
            "Invalid test authorization result"
        )

    matches = [
        candidate
        for candidate in candidates
        if candidate["installation_id"] == installation
    ]

    if len(matches) != 1:
        return {"status": "device_unavailable"}

    device_id = matches[0]["device_id"]

    if not _positive_identifier(device_id):
        raise APNsTestError(
            "Invalid authorized device"
        )

    # Bind the selected installation to the current session.
    cur.execute(
        """
        SELECT master_admin_apns_device_id
        FROM public.master_admin_apns_devices
        WHERE master_admin_apns_device_id = %s
          AND master_admin_user_id = %s
          AND master_admin_api_session_id = %s
          AND installation_id = %s::uuid
          AND api_environment = %s
          AND apns_environment = %s
          AND bundle_identifier = %s
          AND push_enabled IS TRUE
          AND revoked_at IS NULL
        FOR UPDATE
        """,
        (
            device_id,
            user_id,
            session_id,
            installation,
            *scope,
            BUNDLE_IDENTIFIER,
        ),
    )

    if cur.fetchone() != (device_id,):
        return {"status": "device_unavailable"}

    fingerprint = hashlib.sha256(
        (
            TEST_SOURCE + ":" +
            str(user_id) + ":" + request_uuid
        ).encode("ascii")
    ).hexdigest()

    # Expire abandoned tests before checking for duplicates
    # or outstanding reservations. The account remains locked.
    expire_pending_tests(
        cur=cur,
        user_id=user_id,
        scope=scope,
    )

    # Replay of the same request never creates another event.
    cur.execute(
        """
        SELECT
            e.master_admin_alert_event_id,
            l.master_admin_apns_delivery_id,
            l.master_admin_apns_device_id,
            l.status
        FROM public.master_admin_alert_events e
        LEFT JOIN public.master_admin_apns_deliveries l
          ON l.master_admin_alert_event_id =
             e.master_admin_alert_event_id
        WHERE e.master_admin_user_id = %s
          AND e.alert_category = %s
          AND e.source_related_type = %s
          AND e.fingerprint = %s
        """,
        (
            user_id,
            TEST_CATEGORY,
            TEST_SOURCE,
            fingerprint,
        ),
    )

    existing = cur.fetchall()

    if existing:
        if (
            len(existing) != 1
            or existing[0][2] != device_id
            or not _positive_identifier(existing[0][0])
            or not _positive_identifier(existing[0][1])
        ):
            raise APNsTestError(
                "Test request identity conflict"
            )

        return {
            "status": "already_reserved",
            "notification_id": existing[0][0],
            "delivery_id": existing[0][1],
            "delivery_status": existing[0][3],
        }

    # Do not accumulate outstanding test deliveries.
    cur.execute(
        """
        SELECT EXISTS (
            SELECT 1
            FROM public.master_admin_alert_events e
            JOIN public.master_admin_apns_deliveries l
              ON l.master_admin_alert_event_id =
                 e.master_admin_alert_event_id
            WHERE e.master_admin_user_id = %s
              AND e.alert_category = %s
              AND e.source_related_type = %s
              AND l.status IN ('pending', 'attempting')
        )
        """,
        (user_id, TEST_CATEGORY, TEST_SOURCE),
    )

    if cur.fetchone() != (False,):
        return {"status": "test_already_pending"}

    # Account-wide cooldown, independent of request UUID.
    cur.execute(
        """
        SELECT EXISTS (
            SELECT 1
            FROM public.master_admin_alert_events
            WHERE master_admin_user_id = %s
              AND alert_category = %s
              AND source_related_type = %s
              AND reserved_at >
                  clock_timestamp()
                  - (%s * INTERVAL '1 second')
        )
        """,
        (
            user_id,
            TEST_CATEGORY,
            TEST_SOURCE,
            TEST_COOLDOWN_SECONDS,
        ),
    )

    if cur.fetchone() != (False,):
        return {"status": "cooldown_active"}

    cur.execute(
        """
        INSERT INTO public.master_admin_alert_events (
            master_admin_user_id,
            alert_category,
            alert_key,
            fingerprint,
            severity,
            source_category,
            source_related_type,
            alert_title,
            alert_message,
            cooldown_minutes,
            reserved_at,
            completed_at,
            created_at,
            updated_at
        )
        VALUES (
            %s, %s, %s, %s,
            'INFO', 'APNS_TEST', %s,
            %s, %s, 1,
            statement_timestamp(),
            statement_timestamp(),
            statement_timestamp(),
            statement_timestamp()
        )
        RETURNING master_admin_alert_event_id
        """,
        (
            user_id,
            TEST_CATEGORY,
            TEST_SOURCE,
            fingerprint,
            TEST_SOURCE,
            TEST_TITLE,
            TEST_MESSAGE,
        ),
    )

    event = cur.fetchone()

    if (
        not event
        or len(event) != 1
        or not _positive_identifier(event[0])
    ):
        raise APNsTestError(
            "Test event reservation failed"
        )

    event_id = event[0]

    cur.execute(
        """
        INSERT INTO public.master_admin_apns_deliveries (
            master_admin_alert_event_id,
            master_admin_apns_device_id
        )
        VALUES (%s, %s)
        RETURNING master_admin_apns_delivery_id
        """,
        (event_id, device_id),
    )

    delivery = cur.fetchone()

    if (
        not delivery
        or len(delivery) != 1
        or not _positive_identifier(delivery[0])
    ):
        raise APNsTestError(
            "Test delivery reservation failed"
        )

    return {
        "status": "reserved",
        "notification_id": event_id,
        "delivery_id": delivery[0],
        "delivery_status": "pending",
    }
