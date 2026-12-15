"""Read-only combined Master Admin backup execution history."""

from datetime import datetime, timedelta, timezone


HISTORY_DAYS = 365
HISTORY_FILTERS = frozenset({
    "all",
    "reported",
    "manual",
})


class BackupHistoryError(ValueError):
    pass


def read_system_backup_history(
    cur,
    *,
    kind="all",
    limit=50,
    offset=0,
    now=None,
):
    """Return recorded backup executions without modifying records."""

    if kind not in HISTORY_FILTERS:
        raise BackupHistoryError("invalid_history_filter")

    if type(limit) is not int or not 1 <= limit <= 200:
        raise BackupHistoryError("invalid_history_limit")

    if type(offset) is not int or not 0 <= offset <= 100000:
        raise BackupHistoryError("invalid_history_offset")

    now = now or datetime.now(timezone.utc)

    if not isinstance(now, datetime) or now.utcoffset() is None:
        raise BackupHistoryError("invalid_history_timestamp")

    cutoff = now - timedelta(days=HISTORY_DAYS)

    cur.execute(
        """
        WITH reported_runs AS (
            SELECT DISTINCT ON (
                source_key,
                run_started_at
            )
                source_key,
                run_started_at,
                run_finished_at,
                run_status,
                icloud_status,
                peachvault_status,
                failure_code
            FROM master_admin_backup_reports
            WHERE run_status IN ('success', 'failed')
              AND run_started_at IS NOT NULL
              AND run_finished_at IS NOT NULL
              AND run_finished_at >= %(cutoff)s
              AND run_finished_at <= %(now)s
            ORDER BY
                source_key,
                run_started_at,
                reported_at DESC,
                backup_report_id DESC
        ),
        combined AS (
            SELECT
                'reported:' || source_key || ':' ||
                    EXTRACT(EPOCH FROM run_started_at)::text
                    AS id,
                'reported'::text AS kind,
                source_key::text AS source_key,
                NULL::text AS request_source,
                NULL::timestamptz AS requested_at,
                run_started_at AS started_at,
                run_finished_at AS finished_at,
                run_finished_at AS event_at,
                CASE
                    WHEN run_status = 'success'
                        THEN 'succeeded'
                    ELSE 'failed'
                END AS status,
                icloud_status::text AS icloud_status,
                peachvault_status::text AS peachvault_status,
                failure_code::text AS failure_code
            FROM reported_runs

            UNION ALL

            SELECT
                'manual:' || id::text AS id,
                'manual'::text AS kind,
                NULL::text AS source_key,
                request_source::text AS request_source,
                requested_at,
                started_at,
                finished_at,
                COALESCE(
                    finished_at,
                    started_at,
                    requested_at
                ) AS event_at,
                CASE
                    WHEN status = 'pending'
                         AND expires_at <= %(now)s
                        THEN 'expired'
                    ELSE status::text
                END AS status,
                icloud_status::text AS icloud_status,
                peachvault_status::text AS peachvault_status,
                failure_code::text AS failure_code
            FROM master_admin_backup_requests
        )
        SELECT
            id,
            kind,
            source_key,
            request_source,
            requested_at,
            started_at,
            finished_at,
            event_at,
            status,
            icloud_status,
            peachvault_status,
            failure_code
        FROM combined
        WHERE event_at >= %(cutoff)s
          AND event_at <= %(now)s
          AND (
              %(kind)s = 'all'
              OR kind = %(kind)s
          )
        ORDER BY event_at DESC, id DESC
        LIMIT %(limit)s
        OFFSET %(offset)s
        """,
        {
            "now": now,
            "cutoff": cutoff,
            "kind": kind,
            "limit": limit + 1,
            "offset": offset,
        },
    )

    columns = [column[0] for column in cur.description]

    rows = cur.fetchall()

    items = []

    for row in rows[:limit]:
        item = dict(zip(columns, row))

        for key, value in item.items():
            if isinstance(value, datetime):
                item[key] = value.isoformat()

        items.append(item)

    return {
        "items": items,
        "kind": kind,
        "limit": limit,
        "offset": offset,
        "has_more": len(rows) > limit,
        "history_days": HISTORY_DAYS,
        "checked_at": now.isoformat(),
    }



def parse_history_query(args):
    if set(args) - {"kind", "offset"}:
        raise BackupHistoryError("invalid_history_query")

    if any(len(args.getlist(key)) != 1 for key in args):
        raise BackupHistoryError("invalid_history_query")

    kind = args.get("kind", "all")
    offset = args.get("offset", "0")

    if kind not in HISTORY_FILTERS:
        raise BackupHistoryError("invalid_history_filter")

    if (
        not isinstance(offset, str)
        or not 1 <= len(offset) <= 6
        or not offset.isascii()
        or not offset.isdigit()
    ):
        raise BackupHistoryError("invalid_history_offset")

    offset = int(offset)

    if not 0 <= offset <= 100000:
        raise BackupHistoryError("invalid_history_offset")

    return {
        "kind": kind,
        "offset": offset,
        "limit": 50,
    }


def register_system_backup_history_api(
    app,
    *,
    get_connection,
    require_master_admin,
):
    from flask import jsonify, request

    def respond(payload, status=200):
        response = jsonify(payload)
        response.status_code = status
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/api/master-admin/system-backup-history")
    @require_master_admin
    def master_admin_api_system_backup_history():

        try:
            options = parse_history_query(request.args)
        except BackupHistoryError:
            return respond({
                "success": False,
                "error": "invalid_history_query",
            }, 400)

        conn = None

        try:
            conn = get_connection()

            conn.set_session(
                readonly=True,
                autocommit=False,
            )

            with conn:
                with conn.cursor() as cur:
                    page = read_system_backup_history(
                        cur,
                        **options,
                    )

            return respond({
                "success": True,
                "history": page,
            })

        except Exception:
            app.logger.error(
                "Master Admin system backup history unavailable."
            )

            return respond({
                "success": False,
                "error": "backup_history_unavailable",
            }, 503)

        finally:
            if conn is not None:
                conn.close()
