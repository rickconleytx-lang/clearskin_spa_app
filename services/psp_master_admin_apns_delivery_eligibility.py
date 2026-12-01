"""Fail-closed APNs delivery eligibility.

This module does not send notifications or decrypt tokens.

Call immediately before delivery in a controlled DB transaction.
The caller owns commit/rollback and must not reuse stale results.
Account-security lifecycle hooks are additionally required to
invalidate devices when an account changes and later recovers.
"""

from datetime import datetime


class APNsDeliveryEligibilityError(ValueError):
    """Invalid delivery authorization or calling contract."""


def _positive_user_id(value):
    if type(value) is not int or value <= 0:
        raise APNsDeliveryEligibilityError(
            "Invalid Master Admin identifier."
        )
    return value


def _environment(value, allowed):
    if not isinstance(value, str) or value not in allowed:
        raise APNsDeliveryEligibilityError(
            "Invalid APNs delivery environment."
        )
    return value


def _bundle(value):
    if (
        not isinstance(value, str)
        or not value
        or value != value.strip()
        or len(value) > 255
    ):
        raise APNsDeliveryEligibilityError(
            "Invalid application bundle identifier."
        )
    return value


def _revocation_reason(row):
    (
        device_id,
        installation_id,
        token_hmac,
        ciphertext,
        registered_version,
        registered_password_marker,
        account_active,
        account_role,
        must_change_password,
        current_version,
        password_changed_at,
    ) = row

    if account_active is not True:
        return "account_inactive"

    if str(account_role or "").strip() != "master_admin":
        return "role_changed"

    if must_change_password is not False:
        return "password_change_required"

    if (
        type(registered_version) is not int
        or registered_version < 0
        or type(current_version) is not int
        or current_version < 0
    ):
        return "invalid_security_snapshot"

    if registered_version != current_version:
        return "security_version_changed"

    if (
        registered_password_marker is not None
        and not isinstance(registered_password_marker, str)
    ):
        return "invalid_security_snapshot"

    if password_changed_at is None:
        current_marker = None
    elif isinstance(password_changed_at, datetime):
        current_marker = password_changed_at.isoformat()
    else:
        return "invalid_security_snapshot"

    if registered_password_marker != current_marker:
        return "password_changed"

    return None


def lock_apns_delivery_account(*, cur, user_id):
    """Acquire the account lock before preferences or devices.

    Retain the lock through commit or rollback. This function
    does not independently establish delivery authorization.
    """

    user_id = _positive_user_id(user_id)

    cur.execute(
        """
        SELECT user_id
        FROM public.users
        WHERE user_id = %s
        FOR SHARE
        """,
        (user_id,),
    )

    return cur.fetchone() == (user_id,)


def select_eligible_apns_devices(
    *,
    cur,
    user_id,
    api_environment,
    apns_environment,
    bundle_identifier,
):
    """Return currently authorized encrypted delivery candidates.

    All environment parameters must be set by trusted server code.
    The function locks the account first, then device rows, and revokes
    security-invalid registrations within the caller's transaction.

    A caller must commit revocations, and must not send notifications
    from a cached result after ending the authorization transaction.
    This function does not grant independent delivery permission
    after its locks are released.
    """
    user_id = _positive_user_id(user_id)

    api_environment = _environment(
        api_environment, {"local", "live"}
    )

    apns_environment = _environment(
        apns_environment, {"development", "production"}
    )

    bundle_identifier = _bundle(bundle_identifier)

    # Establish account-first locking explicitly, rather than
    # relying on the execution plan of a joined locking query.
    if not lock_apns_delivery_account(
        cur=cur, user_id=user_id
    ):
        return []

    cur.execute(
        """
        SELECT
            d.master_admin_apns_device_id,
            d.installation_id,
            d.device_token_hmac,
            d.device_token_ciphertext,
            d.registered_security_session_version,
            d.registered_password_changed_at_marker,
            u.active,
            u.role,
            u.must_change_password,
            u.security_session_version,
            u.password_changed_at
        FROM master_admin_apns_devices d
        JOIN users u
          ON u.user_id = d.master_admin_user_id
        WHERE d.master_admin_user_id = %s
          AND d.api_environment = %s
          AND d.apns_environment = %s
          AND d.bundle_identifier = %s
          AND d.push_enabled = TRUE
          AND d.revoked_at IS NULL
        ORDER BY d.master_admin_apns_device_id
        FOR UPDATE OF d
        """,
        (
            user_id,
            api_environment,
            apns_environment,
            bundle_identifier,
        ),
    )

    rows = cur.fetchall()
    authorized = []

    for row in rows:
        if not isinstance(row, (tuple, list)) or len(row) != 11:
            raise APNsDeliveryEligibilityError(
                "Malformed device authorization record."
            )

        reason = _revocation_reason(row)

        if reason is not None:
            cur.execute(
                """
                UPDATE master_admin_apns_devices
                SET push_enabled = FALSE,
                    revoked_at = NOW(),
                    revoked_reason = %s,
                    updated_at = NOW()
                WHERE master_admin_apns_device_id = %s
                  AND master_admin_user_id = %s
                  AND push_enabled = TRUE
                  AND revoked_at IS NULL
                """,
                (reason, row[0], user_id),
            )
            continue

        authorized.append(
            {
                "device_id": row[0],
                "installation_id": str(row[1]),
                "device_token_hmac": row[2],
                "device_token_ciphertext": row[3],
                "api_environment": api_environment,
                "apns_environment": apns_environment,
                "bundle_identifier": bundle_identifier,
            }
        )

    return authorized
