"""Fail-closed Master Admin APNs preference authorization.

This service does not send notifications, decrypt tokens,
commit transactions, or create delivery records.

The caller must obtain the alert category from the persisted
alert event, not from an untrusted notification request.

CRITICAL: Use the same PostgreSQL cursor and transaction
through the protected submission operation. Do not commit
or roll back between authorization and the bounded network
submission. The caller owns transaction completion.
"""

from services.psp_master_admin_apns_delivery_eligibility import (
    lock_apns_delivery_account,
    select_eligible_apns_devices,
)


class APNsPushAuthorizationError(ValueError):
    """Invalid push authorization request or database shape."""


_CATEGORY_INDEX = {
    "security": 1,
    "system_integration": 2,
    "account_lockout": 3,
    "system_health": 4,
}


def select_push_authorized_apns_devices(
    *,
    cur,
    user_id,
    alert_category,
    api_environment,
    apns_environment,
    bundle_identifier,
):
    """Return encrypted candidates only after preference authorization.

    The account receives a PostgreSQL FOR SHARE lock first.
    Notification settings are locked second, followed by
    eligible devices using the same cursor and transaction.

    Neither this function nor the existing eligibility function
    submits an APNs request. All authorization locks must remain held until
    the caller finishes its protected submission operation.

    Missing settings, disabled push, or disabled category
    always return an empty list.

    Unexpected SQL errors propagate so callers fail closed.
    """
    if type(user_id) is not int or user_id <= 0:
        raise APNsPushAuthorizationError(
            "A positive Master Admin user ID is required"
        )

    if (
        type(alert_category) is not str
        or alert_category not in _CATEGORY_INDEX
    ):
        raise APNsPushAuthorizationError(
            "Unsupported Master Admin alert category"
        )

    # Match account security and profile-update locking order.
    if not lock_apns_delivery_account(
        cur=cur, user_id=user_id
    ):
        return []

    # Fixed SQL only. Alert category never becomes SQL text.
    # Row order must match _CATEGORY_INDEX.
    cur.execute(
        """
        SELECT
            push_alerts_enabled,
            security_alerts_enabled,
            system_integration_alerts_enabled,
            account_lockout_alerts_enabled,
            system_health_alerts_enabled
        FROM public.master_admin_notification_settings
        WHERE user_id = %s
        FOR SHARE
        """,
        (user_id,),
    )

    settings = cur.fetchone()

    if settings is None:
        return []

    if (
        not isinstance(settings, (tuple, list))
        or len(settings) != 5
    ):
        raise APNsPushAuthorizationError(
            "Unexpected notification preference record"
        )

    if settings[0] is not True:
        return []

    if settings[_CATEGORY_INDEX[alert_category]] is not True:
        return []

    # Existing device eligibility checks account security,
    # device revocation, registered security snapshots,
    # bundle identity, API environment, and APNs environment.
    #
    # It returns encrypted device credentials and does not
    # perform a network send or end the caller's transaction.
    return select_eligible_apns_devices(
        cur=cur,
        user_id=user_id,
        api_environment=api_environment,
        apns_environment=apns_environment,
        bundle_identifier=bundle_identifier,
    )
