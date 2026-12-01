"""Shared transactional Master Admin session authorization.

The caller owns the database transaction and must retain
authorization locks until commit or rollback.
No connections, network requests or commits occur here.
"""

from datetime import timedelta


def lock_authorized_session(
    *,
    cur,
    user_id,
    session_id,
    inactivity_minutes,
    account_write=False,
):
    """Revalidate authorization inside the operation transaction.

    Lock the session first, followed by its owning account.
    The caller must retain both locks until commit or rollback.
    No session activity or notification data is modified here.

    Preference writers must request account_write=True before
    acquiring the account lock. Existing callers retain shared
    account authorization locks by default.
    """

    if type(account_write) is not bool:
        raise ValueError("Invalid account lock mode")

    account_lock = (
        "FOR NO KEY UPDATE" if account_write else "FOR SHARE"
    )

    cur.execute(
        """
        SELECT
            security_session_version,
            password_changed_at_marker,
            last_activity_at,
            absolute_expires_at,
            revoked_at
        FROM public.master_admin_api_sessions
        WHERE master_admin_api_session_id = %s
          AND master_admin_user_id = %s
        FOR SHARE
        """,
        (session_id, user_id),
    )

    session = cur.fetchone()

    if session is None:
        return False

    (
        session_version,
        session_password_marker,
        last_activity_at,
        absolute_expires_at,
        revoked_at,
    ) = session

    if revoked_at is not None:
        return False

    cur.execute(
        f"""
        SELECT
            active,
            role,
            must_change_password,
            security_session_version,
            password_changed_at
        FROM public.users
        WHERE user_id = %s
        {account_lock}
        """,
        (user_id,),
    )

    account = cur.fetchone()

    if account is None:
        return False

    (
        active,
        role,
        must_change_password,
        current_version,
        password_changed_at,
    ) = account

    current_password_marker = (
        password_changed_at.isoformat()
        if password_changed_at is not None
        else None
    )

    # Evaluate expiration after acquiring both locks.
    # NOW() would represent the transaction start time.
    cur.execute("SELECT clock_timestamp()")
    now = cur.fetchone()[0]

    return bool(
        active
        and str(role or "").strip() == "master_admin"
        and not bool(must_change_password)
        and current_version == session_version
        and current_password_marker == session_password_marker
        and absolute_expires_at > now
        and last_activity_at > (
            now - timedelta(minutes=inactivity_minutes)
        )
    )
