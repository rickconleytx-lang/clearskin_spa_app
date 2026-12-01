"""Authenticated Master Admin Notification History API.

This blueprint is not active until explicitly registered.

Initial development is restricted to the configured Local
environment. No notification delivery is performed here.
"""

import os
from services.psp_master_admin_session_authorization import (
    lock_authorized_session,
)

from flask import Blueprint, g, jsonify, request

from services.psp_master_admin_notification_history import (
    NotificationHistoryError,
    list_notifications,
    mark_notification_read,
    mark_all_notifications_read,
)





def create_master_admin_notification_history_blueprint(
    *,
    auth_required,
    connection_factory,
    session_inactivity_minutes,
):
    if not callable(auth_required):
        raise TypeError("Authentication dependency required")

    if not callable(connection_factory):
        raise TypeError("Database dependency required")

    if (
        type(session_inactivity_minutes) is not int
        or session_inactivity_minutes <= 0
    ):
        raise ValueError("Valid session inactivity limit required")

    bp = Blueprint(
        "psp_master_admin_notification_history",
        __name__,
        url_prefix="/api/master-admin/notifications",
    )

    @bp.after_request
    def prevent_response_caching(response):
        response.headers["Cache-Control"] = "no-store"
        return response

    def error(code, status):
        return jsonify({
            "success": False,
            "error": code,
        }), status

    def authenticated_identity():
        context = getattr(g, "master_admin_api", None)

        if not isinstance(context, dict):
            return None

        if context.get("role") != "master_admin":
            return None

        user_id = context.get("master_admin_user_id")

        if type(user_id) is not int or user_id <= 0:
            return None

        return user_id

    def local_environment_enabled():
        return os.environ.get(
            "PSP_APNS_API_ENVIRONMENT", ""
        ).strip() == "local"

    def execute(operation):
        if not local_environment_enabled():
            return error("notifications_unavailable", 503)

        user_id = authenticated_identity()

        if user_id is None:
            return error("forbidden", 403)

        session_id = g.master_admin_api.get(
            "master_admin_api_session_id"
        )

        if (
            type(session_id) is not int
            or not 0 < session_id <= 9223372036854775807
        ):
            return error("session_invalid", 401)

        conn = None
        cur = None

        try:
            conn = connection_factory()
            conn.autocommit = False
            cur = conn.cursor()

            if not lock_authorized_session(
                cur=cur,
                user_id=user_id,
                session_id=session_id,
                inactivity_minutes=session_inactivity_minutes,
            ):
                conn.rollback()
                return error("session_invalid", 401)

            result = operation(cur, user_id)

            if result is None:
                conn.rollback()
                return error("notification_not_found", 404)

            conn.commit()

            return jsonify({
                "success": True,
                **result,
            })

        except NotificationHistoryError:
            if conn is not None:
                try:
                    conn.rollback()
                except Exception:
                    pass

            return error("invalid_request", 400)

        except Exception:
            if conn is not None:
                try:
                    conn.rollback()
                except Exception:
                    pass

            return error("notifications_unavailable", 503)

        finally:
            if cur is not None:
                try:
                    cur.close()
                except Exception:
                    pass

            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass

    def parse_positive_integer(value, maximum):
        if (
            not isinstance(value, str)
            or not value.isascii()
            or not value.isdecimal()
            or len(value) > 19
        ):
            raise NotificationHistoryError(
                "Invalid integer parameter"
            )

        result = int(value)

        if not 1 <= result <= maximum:
            raise NotificationHistoryError(
                "Integer parameter out of range"
            )

        return result

    @bp.route("", methods=["GET"])
    @auth_required
    def notification_history():
        if set(request.args) - {"limit", "before_id"}:
            return error("invalid_request", 400)

        if any(
            len(request.args.getlist(key)) != 1
            for key in request.args
        ):
            return error("invalid_request", 400)

        try:
            limit = parse_positive_integer(
                request.args.get("limit", "50"),
                100,
            )

            before_id = request.args.get("before_id")

            if before_id is not None:
                before_id = parse_positive_integer(
                    before_id,
                    9223372036854775807,
                )

        except NotificationHistoryError:
            return error("invalid_request", 400)

        return execute(
            lambda cur, user_id: list_notifications(
                cur=cur,
                user_id=user_id,
                limit=limit,
                before_id=before_id,
            )
        )

    @bp.route("/<int:notification_id>/read", methods=["POST"])
    @auth_required
    def read_notification(notification_id):
        if request.args or request.get_data():
            return error("invalid_request", 400)

        return execute(
            lambda cur, user_id: mark_notification_read(
                cur=cur,
                user_id=user_id,
                notification_id=notification_id,
            )
        )

    @bp.route("/read-all", methods=["POST"])
    @auth_required
    def read_all_notifications():
        if request.args or request.get_data():
            return error("invalid_request", 400)

        return execute(
            lambda cur, user_id: mark_all_notifications_read(
                cur=cur,
                user_id=user_id,
            )
        )

    return bp
