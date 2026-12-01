"""Transactional Master Admin APNs preference management.

The caller must authenticate the session and retain authorization
locks throughout the transaction.

For writes, the caller must acquire the account's FOR NO KEY UPDATE
lock during session authorization, not upgrade a shared account lock
afterward.

The audit callback must write through the same database transaction.
This service does not commit, register devices, enqueue alerts,
or submit notifications.
"""

from werkzeug.security import check_password_hash


FIELDS = (
    "push_alerts_enabled",
    "security_alerts_enabled",
    "system_integration_alerts_enabled",
    "account_lockout_alerts_enabled",
    "system_health_alerts_enabled",
)

DEFAULTS = (False, True, True, True, True)


class APNsPreferenceError(ValueError):
    """Invalid push preference operation."""


def _validate_user(user_id):
    if type(user_id) is not int or not 0 < user_id <= 2147483647:
        raise APNsPreferenceError(
            "Invalid Master Admin identifier"
        )


def _decode(row):
    if row is None:
        return None, dict(zip(FIELDS, DEFAULTS))

    if (
        not isinstance(row, (tuple, list))
        or len(row) != 6
        or type(row[0]) is not int
        or row[0] <= 0
        or any(type(value) is not bool for value in row[1:])
    ):
        raise APNsPreferenceError(
            "Invalid stored notification preferences"
        )

    return row[0], dict(zip(FIELDS, row[1:]))


def _read(cur, user_id, for_update=False):
    sql = """
        SELECT
            master_admin_notification_setting_id,
            push_alerts_enabled,
            security_alerts_enabled,
            system_integration_alerts_enabled,
            account_lockout_alerts_enabled,
            system_health_alerts_enabled
        FROM public.master_admin_notification_settings
        WHERE user_id = %s
    """

    # Only fixed, internally controlled lock clauses.
    sql += " FOR UPDATE" if for_update else " FOR SHARE"

    cur.execute(sql, (user_id,))

    return _decode(cur.fetchone())


def get_push_preferences(*, cur, user_id):
    """Read the master switch and shared alert categories."""

    _validate_user(user_id)

    _, preferences = _read(cur, user_id)

    return preferences


def set_push_preference(
    *,
    cur,
    user_id,
    enabled,
    current_password,
    audit,
):
    """Change only the independently opted-in push preference.

    Requires a transactionally authorized session and an account
    write lock acquired by the caller.

    The audit callback receives controlled event details only.
    It must never receive the password or password hash.
    """

    _validate_user(user_id)

    if (
        type(enabled) is not bool
        or type(current_password) is not str
        or len(current_password) > 1024
        or not callable(audit)
    ):
        raise APNsPreferenceError(
            "Invalid push preference request"
        )

    cur.execute(
        """
        SELECT password_hash
        FROM public.users
        WHERE user_id = %s
          AND active = TRUE
          AND role = 'master_admin'
          AND must_change_password = FALSE
        FOR NO KEY UPDATE
        """,
        (user_id,),
    )

    account = cur.fetchone()

    if (
        not isinstance(account, (tuple, list))
        or len(account) != 1
        or not isinstance(account[0], str)
        or not account[0]
    ):
        raise APNsPreferenceError(
            "Master Admin account unavailable"
        )

    password_hash = account[0]

    setting_id, preferences = _read(
        cur,
        user_id,
        for_update=True,
    )

    previous = preferences["push_alerts_enabled"]

    # Match the existing profile API: an unchanged preference
    # does not require password verification or a write.
    if enabled == previous:
        return {
            "status": "success",
            "changed": False,
            "preferences": preferences,
        }

    if (
        not current_password
        or not check_password_hash(
            password_hash,
            current_password,
        )
    ):
        audit(
            cur=cur,
            user_id=user_id,
            setting_id=setting_id,
            action="password_verification_failed",
            previous=previous,
            requested=enabled,
        )

        return {
            "status": "current_password_incorrect",
            "changed": False,
        }

    cur.execute(
        """
        INSERT INTO public.master_admin_notification_settings (
            user_id,
            push_alerts_enabled,
            created_by,
            updated_by
        )
        VALUES (%s, %s, %s, %s)
        ON CONFLICT (user_id)
        DO UPDATE SET
            push_alerts_enabled = EXCLUDED.push_alerts_enabled,
            updated_by = EXCLUDED.updated_by,
            updated_at = clock_timestamp()
        RETURNING
            master_admin_notification_setting_id,
            push_alerts_enabled,
            security_alerts_enabled,
            system_integration_alerts_enabled,
            account_lockout_alerts_enabled,
            system_health_alerts_enabled
        """,
        (user_id, enabled, user_id, user_id),
    )

    updated_id, updated = _decode(cur.fetchone())

    if (
        updated_id is None
        or updated["push_alerts_enabled"] != enabled
    ):
        raise APNsPreferenceError(
            "Push preference update not confirmed"
        )

    # The account write lock serializes this cancellation
    # with enqueue and protected provider submission.
    #
    # Never reopen existing deliveries after an OFF-to-ON cycle.
    # Revoke account devices when push authorization is withdrawn.
    # Preserve historical registrations, alert history and attempt
    # metadata. Re-enabling push requires explicit device registration.
    if not enabled:
        cur.execute(
            """
            UPDATE public.master_admin_apns_deliveries AS d
            SET
                status = CASE
                    WHEN d.status = 'pending' THEN 'skipped'
                    ELSE 'uncertain'
                END,
                provider_reason = 'PushPreferenceDisabled',
                finalized_at = clock_timestamp(),
                updated_at = clock_timestamp()
            FROM public.master_admin_apns_devices AS device
            WHERE d.master_admin_apns_device_id =
                  device.master_admin_apns_device_id
              AND device.master_admin_user_id = %s
              AND d.status IN ('pending', 'attempting')
            """,
            (user_id,),
        )

        # Revoke every non-revoked registration owned by this account.
        # Retain the account write lock and the existing transaction.
        # Do not reactivate devices when push alerts are enabled again.
        cur.execute(
            """
            UPDATE public.master_admin_apns_devices
            SET push_enabled = FALSE,
                revoked_at = NOW(),
                revoked_reason = 'account_push_disabled',
                updated_at = NOW()
            WHERE master_admin_user_id = %s
              AND revoked_at IS NULL
            """,
            (user_id,),
        )

    audit(
        cur=cur,
        user_id=user_id,
        setting_id=updated_id,
        action="push_preference_changed",
        previous=previous,
        requested=enabled,
    )

    return {
        "status": "success",
        "changed": True,
        "preferences": updated,
    }


def cancel_disabled_category_deliveries(
    *,
    cur,
    user_id,
    previous,
    updated,
):
    """Finalize APNs deliveries for categories changing ON to OFF.

    Caller must hold the account write lock and retain it until
    commit or rollback. Call after saving verified preferences,
    within the same transaction as the audit record.

    Does not modify Email/SMS deliveries, device registrations,
    alert history or terminal APNs deliveries.
    """

    _validate_user(user_id)

    if (
        not isinstance(previous, dict)
        or not isinstance(updated, dict)
    ):
        raise APNsPreferenceError(
            "Invalid category preferences"
        )

    disabled = []

    for field in FIELDS[1:]:
        before = previous.get(field)
        after = updated.get(field)

        if type(before) is not bool or type(after) is not bool:
            raise APNsPreferenceError(
                "Invalid category preference value"
            )

        if before and not after:
            disabled.append(
                field[:-len("_alerts_enabled")]
            )

    if not disabled:
        return 0

    # Existing installations without the APNs ledger retain
    # their original notification preference behavior.
    cur.execute(
        """
        SELECT to_regclass(
            'public.master_admin_apns_deliveries'
        ) IS NOT NULL
        """
    )

    installed = cur.fetchone()

    if installed == (False,):
        return 0

    if installed != (True,):
        raise APNsPreferenceError(
            "Unable to verify APNs delivery schema"
        )

    cur.execute(
        """
        UPDATE public.master_admin_apns_deliveries AS d
        SET
            status = CASE
                WHEN d.status = 'pending' THEN 'skipped'
                ELSE 'uncertain'
            END,
            provider_reason = 'CategoryPreferenceDisabled',
            finalized_at = clock_timestamp(),
            updated_at = clock_timestamp()
        FROM
            public.master_admin_alert_events AS e,
            public.master_admin_apns_devices AS device
        WHERE d.master_admin_alert_event_id =
              e.master_admin_alert_event_id
          AND d.master_admin_apns_device_id =
              device.master_admin_apns_device_id
          AND e.master_admin_user_id = %s
          AND device.master_admin_user_id = %s
          AND e.alert_category = ANY(%s)
          AND d.status IN ('pending', 'attempting')
        """,
        (user_id, user_id, disabled),
    )

    return cur.rowcount
