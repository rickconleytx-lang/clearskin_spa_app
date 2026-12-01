"""Master Admin APNs device registration database operations.

Caller responsibilities:
- Authenticate and authorize the Master Admin API session.
- Derive user_id/session_id from the authenticated server context.
- Derive PSP/APNs environments from trusted server configuration.
- Supply a configured APNsTokenVault.
- Run these operations in a transaction and commit or roll back.
- Never log tokens, ciphertext, or request bodies.

No connections, commits, network calls, or credentials are created here.
"""

from services.psp_master_admin_apns_preferences import (
    get_push_preferences,
)

from services.psp_master_admin_apns_tokens import (
    APNsTokenError,
    BUNDLE_IDENTIFIER,
    normalize_installation_id,
    validate_environment,
)


class APNsRegistrationError(ValueError):
    pass


class APNsPushDisabledError(APNsRegistrationError):
    """Account-wide push authorization is disabled."""


def _authenticated_identifier(value):
    if type(value) is not int or value <= 0:
        raise APNsRegistrationError(
            "Valid authenticated Master Admin context required."
        )
    return value


def register_device(
    *,
    cur,
    vault,
    user_id,
    session_id,
    installation_id,
    device_token,
    api_environment,
    apns_environment,
    consent,
):
    """Register only after explicit user opt-in.

    All identity and environment arguments must come from trusted
    server authentication/configuration, not client JSON.
    """
    user_id = _authenticated_identifier(user_id)
    session_id = _authenticated_identifier(session_id)

    if consent is not True:
        raise APNsRegistrationError(
            "Explicit push notification consent required."
        )

    record = vault.protect(
        device_token=device_token,
        installation_id=installation_id,
        api_environment=api_environment,
        apns_environment=apns_environment,
    )

    # Lock the authenticated session and its owner to obtain the
    # authoritative security snapshot. The API decorator has already
    # validated session inactivity and other login requirements.
    # Never accept these values from the device request body.
    cur.execute(
        """
        SELECT
            s.security_session_version,
            s.password_changed_at_marker,
            u.active,
            u.role,
            u.must_change_password,
            u.security_session_version,
            u.password_changed_at
        FROM master_admin_api_sessions s
        JOIN users u
          ON u.user_id = s.master_admin_user_id
        WHERE s.master_admin_api_session_id = %s
          AND s.master_admin_user_id = %s
          AND s.revoked_at IS NULL
          AND s.absolute_expires_at > NOW()
        FOR SHARE OF s, u
        """,
        (session_id, user_id),
    )

    snapshot = cur.fetchone()

    try:
        (
            session_security_version,
            session_password_marker,
            account_active,
            current_role,
            must_change_password,
            current_security_version,
            password_changed_at,
        ) = snapshot

        current_password_marker = (
            password_changed_at.isoformat()
            if password_changed_at is not None
            else None
        )

        authorized = bool(
            account_active
            and str(current_role or "").strip() == "master_admin"
            and not bool(must_change_password)
            and int(current_security_version or 0)
                == int(session_security_version)
            and current_password_marker == session_password_marker
        )

    except (TypeError, ValueError, AttributeError):
        authorized = False

    if not authorized:
        raise APNsRegistrationError(
            "Master Admin security authorization is invalid."
        )

    # Retain the authenticated account authorization lock.
    # Require account-wide consent before modifying registrations.
    preferences = get_push_preferences(
        cur=cur,
        user_id=user_id,
    )

    if preferences["push_alerts_enabled"] is not True:
        raise APNsPushDisabledError(
            "Account push alerts must be enabled."
        )

    # Lock matching active records. Database unique indexes remain
    # authoritative for concurrent registrations.
    cur.execute(
        """
        SELECT
            master_admin_apns_device_id,
            master_admin_user_id
        FROM master_admin_apns_devices
        WHERE revoked_at IS NULL
          AND (
              (
                  api_environment = %s
                  AND installation_id = %s::uuid
              )
              OR (
                  api_environment = %s
                  AND apns_environment = %s
                  AND bundle_identifier = %s
                  AND device_token_hmac = %s
              )
          )
        FOR UPDATE
        """,
        (
            record["api_environment"],
            record["installation_id"],
            record["api_environment"],
            record["apns_environment"],
            record["bundle_identifier"],
            record["device_token_hmac"],
        ),
    )

    previous = cur.fetchall()

    # A token already belonging to another administrator cannot
    # be silently transferred through this endpoint.
    if any(
        int(owner_id) != user_id
        for _, owner_id in previous
    ):
        raise APNsRegistrationError(
            "Device registration conflict."
        )

    # Revoke prior registrations belonging to this owner so that
    # token rotation and repeated enable actions cannot create
    # duplicate active delivery targets.
    for device_id, _ in previous:
        cur.execute(
            """
            UPDATE master_admin_apns_devices
            SET push_enabled = FALSE,
                revoked_at = NOW(),
                revoked_reason = 'replaced',
                updated_at = NOW()
            WHERE master_admin_apns_device_id = %s
              AND master_admin_user_id = %s
              AND revoked_at IS NULL
            """,
            (device_id, user_id),
        )

    cur.execute(
        """
        INSERT INTO master_admin_apns_devices (
            master_admin_user_id,
            master_admin_api_session_id,
            registered_security_session_version,
            registered_password_changed_at_marker,
            installation_id,
            api_environment,
            apns_environment,
            bundle_identifier,
            device_token_hmac,
            device_token_ciphertext,
            push_enabled
        )
        VALUES (
            %s, %s, %s, %s, %s::uuid, %s, %s, %s, %s, %s, TRUE
        )
        RETURNING master_admin_apns_device_id
        """,
        (
            user_id,
            session_id,
            int(session_security_version),
            session_password_marker,
            record["installation_id"],
            record["api_environment"],
            record["apns_environment"],
            record["bundle_identifier"],
            record["device_token_hmac"],
            record["device_token_ciphertext"],
        ),
    )

    created = cur.fetchone()

    if not created:
        raise APNsRegistrationError(
            "Unable to create device registration."
        )

    return {
        "device_id": int(created[0]),
        "push_enabled": True,
    }


def get_device_registration_status(
    *,
    cur,
    user_id,
    session_id,
    installation_id,
    api_environment,
    apns_environment,
):
    """Read registration status without changing device records.

    Caller must retain transactional session and account
    authorization locks until commit or rollback.

    This operation never retrieves or decrypts device tokens,
    registers devices, or restores revoked registrations.
    """

    user_id = _authenticated_identifier(user_id)
    session_id = _authenticated_identifier(session_id)

    installation = normalize_installation_id(installation_id)

    environment = validate_environment(
        api_environment, {"local", "live"}
    )

    provider_environment = validate_environment(
        apns_environment, {"development", "production"}
    )

    preferences = get_push_preferences(
        cur=cur,
        user_id=user_id,
    )

    if preferences["push_alerts_enabled"] is not True:
        return {
            "registered": False,
            "push_alerts_enabled": False,
        }

    cur.execute(
        """
        SELECT EXISTS (
            SELECT 1
            FROM public.master_admin_apns_devices AS d
            JOIN public.master_admin_api_sessions AS s
              ON s.master_admin_api_session_id =
                 d.master_admin_api_session_id
             AND s.master_admin_user_id =
                 d.master_admin_user_id
            WHERE d.master_admin_user_id = %s
              AND d.master_admin_api_session_id = %s
              AND d.installation_id = %s::uuid
              AND d.api_environment = %s
              AND d.apns_environment = %s
              AND d.bundle_identifier = %s
              AND d.push_enabled = TRUE
              AND d.revoked_at IS NULL
              AND s.revoked_at IS NULL
              AND s.absolute_expires_at > clock_timestamp()
              AND d.registered_security_session_version =
                  s.security_session_version
              AND d.registered_password_changed_at_marker
                  IS NOT DISTINCT FROM
                  s.password_changed_at_marker
        )
        """,
        (
            user_id,
            session_id,
            installation,
            environment,
            provider_environment,
            BUNDLE_IDENTIFIER,
        ),
    )

    row = cur.fetchone()

    if (
        not isinstance(row, (tuple, list))
        or len(row) != 1
        or type(row[0]) is not bool
    ):
        raise RuntimeError(
            "Unable to verify device registration status."
        )

    return {
        "registered": row[0],
        "push_alerts_enabled": True,
    }


def disable_device(
    *,
    cur,
    user_id,
    installation_id,
    api_environment,
):
    """Disable only this authenticated owner's installation."""
    user_id = _authenticated_identifier(user_id)
    installation = normalize_installation_id(installation_id)
    environment = validate_environment(
        api_environment, {"local", "live"}
    )

    cur.execute(
        """
        UPDATE master_admin_apns_devices
        SET push_enabled = FALSE,
            revoked_at = NOW(),
            revoked_reason = 'disabled_by_user',
            updated_at = NOW()
        WHERE master_admin_user_id = %s
          AND installation_id = %s::uuid
          AND api_environment = %s
          AND revoked_at IS NULL
        RETURNING master_admin_apns_device_id
        """,
        (user_id, installation, environment),
    )

    return cur.fetchone() is not None


def revoke_session_devices(
    *,
    cur,
    user_id,
    session_id,
):
    """Revoke devices explicitly associated with a logged-out session.

    Session expiration alone never calls this function.
    """
    user_id = _authenticated_identifier(user_id)
    session_id = _authenticated_identifier(session_id)

    cur.execute(
        """
        UPDATE master_admin_apns_devices
        SET push_enabled = FALSE,
            revoked_at = NOW(),
            revoked_reason = 'session_revoked',
            updated_at = NOW()
        WHERE master_admin_user_id = %s
          AND master_admin_api_session_id = %s
          AND revoked_at IS NULL
        RETURNING master_admin_apns_device_id
        """,
        (user_id, session_id),
    )

    return len(cur.fetchall())


def revoke_session_devices_if_table_exists(
    *, cur, user_id, session_id
):
    """Revoke on explicit logout, even without APNs configuration.

    The unexecuted APNs migration must not break existing logout.
    A missing table is a no-op; other database errors propagate so
    the caller can roll back the whole logout transaction.
    """
    user_id = _authenticated_identifier(user_id)
    session_id = _authenticated_identifier(session_id)

    cur.execute(
        "SELECT to_regclass('master_admin_apns_devices')"
    )
    relation = cur.fetchone()

    if not relation or relation[0] is None:
        return 0

    return revoke_session_devices(
        cur=cur,
        user_id=user_id,
        session_id=session_id,
    )
