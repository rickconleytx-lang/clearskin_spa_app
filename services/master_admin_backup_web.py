"""Session-authenticated Master Admin backup management."""

from datetime import datetime, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

from flask import (
    abort,
    flash,
    make_response,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

from services.backup_monitoring import (
    read_backup_monitoring_summary,
)

from services.master_admin_backup_history import (
    BackupHistoryError,
    parse_history_query,
    read_system_backup_history,
)

from services.master_admin_backup_api import (
    _serialize_request,
    _worker_settings,
    _worker_state,
)

from services.master_admin_backup_requests import (
    BackupRequestError,
    create_backup_request,
    read_backup_request_history,
)


CENTRAL = ZoneInfo("America/Chicago")


def local_timestamp(value):
    if not value:
        return "Not recorded"

    if isinstance(value, str):
        value = datetime.fromisoformat(value)

    return value.astimezone(CENTRAL).strftime(
        "%b %d, %Y at %I:%M:%S %p"
    )


def next_nightly_backup():
    now = datetime.now(CENTRAL)

    boundary = now.replace(
        hour=22,
        minute=0,
        second=0,
        microsecond=0,
    )

    if boundary <= now:
        boundary += timedelta(days=1)

    return local_timestamp(boundary)


def dashboard_backup_health(get_connection):
    conn = None

    try:
        conn = get_connection()

        conn.set_session(
            readonly=True,
            autocommit=False,
        )

        with conn:
            with conn.cursor() as cur:
                summary = read_backup_monitoring_summary(
                    cur
                )

        return summary.get(
            "status_text",
            "Status unavailable",
        )

    except Exception:
        # Backup monitoring must not prevent the
        # existing dashboard from loading.
        return "Status unavailable"

    finally:
        if conn is not None:
            conn.close()


def _admin_identity(cur, *, lock=False):
    user_id = session.get("user_id")

    if type(user_id) is not int or user_id <= 0:
        abort(403)

    query = """
        SELECT role, active, must_change_password
          FROM users
         WHERE user_id = %s
    """

    if lock:
        query += " FOR SHARE"

    cur.execute(query, (user_id,))

    account = cur.fetchone()

    if (
        account is None
        or account[0] != "master_admin"
        or not account[1]
        or account[2]
    ):
        abort(403)

    return str(user_id)


def register_master_admin_backup_web(
    app,
    *,
    get_connection,
    login_required,
    master_admin_required,
    csrf_token,
    csrf_valid,
):
    @app.route(
        "/master-admin/system-backup",
        methods=["GET", "POST"],
    )
    @login_required
    @master_admin_required
    def master_admin_system_backup():

        if request.method == "POST":
            if (
                request.mimetype
                != "application/x-www-form-urlencoded"
                or request.content_length is None
                or request.content_length > 4096
            ):
                abort(400)

            required = {
                "csrf_token",
                "idempotency_key",
                "confirm_backup",
            }

            if set(request.form) != required:
                abort(400)

            if any(
                len(request.form.getlist(key)) != 1
                for key in required
            ):
                abort(400)

            if not csrf_valid(
                request.form["csrf_token"]
            ):
                abort(403)

            if request.form["confirm_backup"] != "yes":
                abort(400)

            conn = None

            try:
                conn = get_connection()

                with conn:
                    with conn.cursor() as cur:
                        identity = _admin_identity(
                            cur, lock=True
                        )

                        if _worker_settings() is None:
                            raise BackupRequestError(
                                "worker_not_configured"
                            )

                        record, created = (
                            create_backup_request(
                                cur,
                                requested_by=identity,
                                request_source="web",
                                idempotency_key=(
                                    request.form[
                                        "idempotency_key"
                                    ]
                                ),
                            )
                        )

                if created:
                    flash(
                        "Manual backup request submitted.",
                        "success",
                    )
                else:
                    flash(
                        "This backup request was already "
                        "submitted.",
                        "info",
                    )

            except BackupRequestError as exc:
                messages = {
                    "backup_request_active":
                        "A manual backup request is "
                        "already active.",
                    "worker_not_configured":
                        "The manual backup worker is "
                        "not configured.",
                }

                flash(
                    messages.get(
                        str(exc),
                        "The backup request could not "
                        "be accepted.",
                    ),
                    "error",
                )

            finally:
                if conn is not None:
                    conn.close()

            response = redirect(
                url_for("master_admin_system_backup"),
                code=303,
            )

            response.headers["Cache-Control"] = (
                "no-store"
            )

            return response

        try:
            history_options = parse_history_query(
                request.args
            )
        except BackupHistoryError:
            abort(400)

        conn = get_connection()

        try:
            conn.set_session(
                readonly=True,
                autocommit=False,
            )

            with conn:
                with conn.cursor() as cur:
                    _admin_identity(cur)

                    monitoring = (
                        read_backup_monitoring_summary(
                            cur
                        )
                    )

                    settings = _worker_settings()

                    worker = _worker_state(
                        cur,
                        settings[0] if settings else None,
                    )

                    records = read_backup_request_history(
                        cur,
                        limit=50,
                    )

                    history_page = read_system_backup_history(
                        cur,
                        **history_options,
                    )

        finally:
            conn.close()

        now = datetime.now(CENTRAL)

        history = []

        for record in records:
            item = _serialize_request(record)

            if (
                record["status"] == "pending"
                and record["expires_at"] <= now
            ):
                item["status"] = "expired"

            history.append(item)

        active = next(
            (
                item for item in history
                if item["status"] in (
                    "pending",
                    "accepted",
                    "running",
                )
            ),
            None,
        )

        last_manual = next(
            (
                item for item in history
                if item["status"] == "succeeded"
            ),
            None,
        )

        response = make_response(
            render_template(
                "master_admin_system_backup.html",
                monitoring=monitoring,
                worker=worker,
                history=history,
                history_page=history_page,
                active=active,
                last_manual=last_manual,
                next_nightly=next_nightly_backup(),
                csrf_token=csrf_token(),
                idempotency_key=str(uuid4()),
                format_time=local_timestamp,
            )
        )

        response.headers["Cache-Control"] = "no-store"

        return response
