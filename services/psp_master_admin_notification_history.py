"""Authoritative Master Admin Notification History.

The caller must supply the authenticated Master Admin user ID
from trusted server-side authentication context.

The caller owns the database transaction.

This service does not acknowledge operational alerts,
modify delivery records, or send notifications.
"""


class NotificationHistoryError(ValueError):
    """Invalid Notification History request."""


def _identifier(value, label):
    if type(value) is not int or not 0 < value <= 9223372036854775807:
        raise NotificationHistoryError(
            "Invalid " + label
        )
    return value


def _timestamp(value):
    return value.isoformat() if value is not None else None


# Exclude ordinary test records. Include only the dedicated
# APNs test category and its reserved source identity.
# Every operation must enforce the same ownership filter.
_OWNER_FILTER = """
    master_admin_user_id = %s
    AND (
        (
            alert_category <> 'push_test'
            AND RIGHT(COALESCE(source_related_type, ''), 5) <> '_test'
        )
        OR (
            alert_category = 'push_test'
            AND source_related_type = 'master_admin_apns_push_test'
        )
    )
"""


def list_notifications(
    *,
    cur,
    user_id,
    limit=50,
    before_id=None,
):
    user_id = _identifier(user_id, "Master Admin identifier")

    if type(limit) is not int or not 1 <= limit <= 100:
        raise NotificationHistoryError("Invalid page size")

    parameters = [user_id]
    pagination = ""

    if before_id is not None:
        before_id = _identifier(
            before_id, "notification identifier"
        )

        cur.execute(
            """
            SELECT created_at
            FROM public.master_admin_alert_events
            WHERE
            """ + _OWNER_FILTER + """
              AND master_admin_alert_event_id = %s
            """,
            (user_id, before_id),
        )

        anchor = cur.fetchone()

        if anchor is None:
            raise NotificationHistoryError(
                "Invalid notification cursor"
            )

        pagination = """
            AND (
                created_at,
                master_admin_alert_event_id
            ) < (%s, %s)
        """

        parameters.extend([anchor[0], before_id])

    cur.execute(
        """
        SELECT
            COUNT(*),
            COUNT(*) FILTER (
                WHERE notification_read_at IS NULL
            )
        FROM public.master_admin_alert_events
        WHERE
        """ + _OWNER_FILTER,
        (user_id,),
    )

    total_count, unread_count = cur.fetchone()

    parameters.append(limit + 1)

    cur.execute(
        """
        SELECT
            master_admin_alert_event_id,
            alert_title,
            alert_message,
            alert_category,
            severity,
            created_at,
            notification_read_at
        FROM public.master_admin_alert_events
        WHERE
        """ + _OWNER_FILTER + pagination + """
        ORDER BY
            created_at DESC,
            master_admin_alert_event_id DESC
        LIMIT %s
        """,
        tuple(parameters),
    )

    rows = cur.fetchall()
    has_more = len(rows) > limit
    rows = rows[:limit]

    notifications = []

    for row in rows:
        notifications.append({
            "notification_id": int(row[0]),
            "title": row[1],
            "message": row[2],
            "category": row[3],
            "severity": row[4],
            "created_at": _timestamp(row[5]),
            "read_at": _timestamp(row[6]),
            "is_read": row[6] is not None,
        })

    return {
        "notifications": notifications,
        "total_count": int(total_count),
        "unread_count": int(unread_count),
        "has_more": has_more,
        "next_before_id": (
            notifications[-1]["notification_id"]
            if has_more and notifications
            else None
        ),
    }


def mark_notification_read(
    *,
    cur,
    user_id,
    notification_id,
):
    user_id = _identifier(user_id, "Master Admin identifier")

    notification_id = _identifier(
        notification_id, "notification identifier"
    )

    cur.execute(
        """
        UPDATE public.master_admin_alert_events
        SET notification_read_at = COALESCE(
            notification_read_at,
            statement_timestamp()
        )
        WHERE
        """ + _OWNER_FILTER + """
          AND master_admin_alert_event_id = %s
        RETURNING
            master_admin_alert_event_id,
            notification_read_at
        """,
        (user_id, notification_id),
    )

    row = cur.fetchone()

    if row is None:
        return None

    return {
        "notification_id": int(row[0]),
        "read_at": _timestamp(row[1]),
        "is_read": True,
    }


def mark_all_notifications_read(
    *,
    cur,
    user_id,
):
    user_id = _identifier(user_id, "Master Admin identifier")

    cur.execute(
        """
        UPDATE public.master_admin_alert_events
        SET notification_read_at = statement_timestamp()
        WHERE
        """ + _OWNER_FILTER + """
          AND notification_read_at IS NULL
        """,
        (user_id,),
    )

    return {
        "marked_read_count": int(cur.rowcount)
    }
