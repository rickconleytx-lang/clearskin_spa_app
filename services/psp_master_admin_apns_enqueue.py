"""Transactional enqueue for newly reserved Master Admin alerts.

No historical backfill, network transport, token decryption,
connection creation or transaction completion occurs here.

The caller must invoke this service during the transaction
that creates the authoritative alert event.
"""

import os

from services.psp_master_admin_apns_delivery_eligibility import (
    lock_apns_delivery_account,
)

from services.psp_master_admin_apns_push_authorization import (
    select_push_authorized_apns_devices,
)

BUNDLE = "com.justpeachydata.PeachSuiteProMasterAdmin"


class APNsEnqueueError(ValueError):
    """Invalid or unsafe APNs enqueue operation."""


def apns_enqueue_enabled():
    """Require explicit Local-development configuration."""

    return (
        os.environ.get(
            "PSP_APNS_API_ENVIRONMENT", ""
        ).strip() == "local"
        and os.environ.get(
            "PSP_APNS_ENVIRONMENT", ""
        ).strip() == "development"
        and os.environ.get(
            "PSP_APNS_ENQUEUE_ENABLED", ""
        ).strip() == "1"
    )


def enqueue_new_alert_apns(*, cur, user_id, alert_event_id):
    """Create pending deliveries for currently authorized devices.

    The owner, category and test-alert status are verified using
    the persisted event. Never accept a caller-supplied category.

    Returns the number of newly inserted delivery records.

    The caller owns commit and rollback. Database errors propagate
    so the caller can roll back the enqueue operation safely.
    """

    if not apns_enqueue_enabled():
        return 0

    if (
        type(user_id) is not int
        or not 0 < user_id <= 2147483647
        or type(alert_event_id) is not int
        or not 0 < alert_event_id <= 9223372036854775807
    ):
        raise APNsEnqueueError(
            "Invalid alert or account identifier"
        )

    # Lock the account before the alert, preferences and devices.
    if not lock_apns_delivery_account(
        cur=cur,
        user_id=user_id,
    ):
        raise APNsEnqueueError(
            "Alert owner not found"
        )

    cur.execute(
        """
        SELECT
            master_admin_user_id,
            alert_category,
            source_related_type
        FROM public.master_admin_alert_events
        WHERE master_admin_alert_event_id = %s
        FOR UPDATE
        """,
        (alert_event_id,),
    )

    event = cur.fetchone()

    if (
        not isinstance(event, (tuple, list))
        or len(event) != 3
        or event[0] != user_id
        or type(event[1]) is not str
        or (
            event[2] is not None
            and type(event[2]) is not str
        )
    ):
        raise APNsEnqueueError(
            "Alert ownership or event data invalid"
        )

    _, category, source_related_type = event

    # Match the literal test-alert exclusion used by history.
    if (
        source_related_type is not None
        and source_related_type.endswith("_test")
    ):
        return 0

    candidates = select_push_authorized_apns_devices(
        cur=cur,
        user_id=user_id,
        alert_category=category,
        api_environment="local",
        apns_environment="development",
        bundle_identifier=BUNDLE,
    )

    if not isinstance(candidates, (list, tuple)):
        raise APNsEnqueueError(
            "Unexpected device authorization result"
        )

    device_ids = set()

    for candidate in candidates:
        if not isinstance(candidate, dict):
            raise APNsEnqueueError(
                "Invalid authorized device record"
            )

        device_id = candidate.get("device_id")

        if (
            type(device_id) is not int
            or not 0 < device_id <= 9223372036854775807
        ):
            raise APNsEnqueueError(
                "Invalid authorized device identifier"
            )

        device_ids.add(device_id)

    inserted = 0

    for device_id in sorted(device_ids):
        cur.execute(
            """
            INSERT INTO public.master_admin_apns_deliveries (
                master_admin_alert_event_id,
                master_admin_apns_device_id
            )
            VALUES (%s, %s)
            ON CONFLICT (
                master_admin_alert_event_id,
                master_admin_apns_device_id
            )
            DO NOTHING
            RETURNING master_admin_apns_delivery_id
            """,
            (alert_event_id, device_id),
        )

        row = cur.fetchone()

        if row is not None:
            if (
                not isinstance(row, (tuple, list))
                or len(row) != 1
                or type(row[0]) is not int
                or row[0] <= 0
            ):
                raise APNsEnqueueError(
                    "Unexpected enqueue result"
                )

            inserted += 1

    return inserted


def try_enqueue_new_alert_apns(*, cur, user_id, alert_event_id):
    """Protect existing alert records from APNs enqueue failures.

    Returns the number of inserted deliveries, or None when
    enqueue fails and its savepoint is successfully rolled back.

    Disabled configuration performs no database operations.

    If savepoint creation or recovery fails, propagate the
    exception. The caller must roll back the outer transaction.

    No transaction commits or provider submissions occur here.
    """

    if not apns_enqueue_enabled():
        return 0

    cur.execute("SAVEPOINT psp_apns_enqueue")

    try:
        inserted = enqueue_new_alert_apns(
            cur=cur,
            user_id=user_id,
            alert_event_id=alert_event_id,
        )

    except Exception as exc:
        cur.execute(
            "ROLLBACK TO SAVEPOINT psp_apns_enqueue"
        )

        cur.execute(
            "RELEASE SAVEPOINT psp_apns_enqueue"
        )

        # Do not expose credentials, SQL parameters,
        # notification contents or raw exception messages.
        print(
            "[MASTER ADMIN APNS ENQUEUE ERROR] "
            + type(exc).__name__,
            flush=True,
        )

        return None

    cur.execute(
        "RELEASE SAVEPOINT psp_apns_enqueue"
    )

    return inserted
