"""Authenticated manual system backup API.

Registration requires PSP's existing Master Admin authentication
decorator and a trusted administrator identity callback.
"""

import hashlib
import hmac
import json
import os
import re
import time

from datetime import datetime, timezone

from flask import Blueprint, jsonify, request

from services.master_admin_backup_requests import (
    BackupRequestError,
    create_backup_request,
    poll_backup_worker,
    report_backup_execution,
    read_backup_request_history,
)


MAX_BODY_BYTES = 8192
SIGNATURE_WINDOW_SECONDS = 60
WORKER_ONLINE_SECONDS = 90

POLL_PATH = "/api/backup-worker/poll"
RESULT_PATH = "/api/backup-worker/result"
ADMIN_PATH = "/api/master-admin/manual-backups"


class BackupAPIError(ValueError):

    def __init__(self, code, status=400):
        super().__init__(code)
        self.code = code
        self.status = status


def _unique_object(pairs):
    result = {}

    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON field")
        result[key] = value

    return result


def _invalid_constant(value):
    raise ValueError("Invalid JSON constant")


def _read_body():
    if request.mimetype != "application/json":
        raise BackupAPIError("json_required", 415)

    size = request.content_length

    if size is None:
        raise BackupAPIError("content_length_required", 411)

    if not 1 <= size <= MAX_BODY_BYTES:
        raise BackupAPIError("invalid_body_size", 413)

    raw = request.stream.read(MAX_BODY_BYTES + 1)

    if len(raw) != size:
        raise BackupAPIError("invalid_body_size")

    return raw


def _decode_body(raw):
    try:
        data = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_unique_object,
            parse_constant=_invalid_constant,
        )
    except (UnicodeError, ValueError, RecursionError):
        raise BackupAPIError("invalid_json") from None

    if not isinstance(data, dict):
        raise BackupAPIError("invalid_json")

    return data


def _fields(data, required, optional=()):
    keys = set(data)

    if not set(required).issubset(keys):
        raise BackupAPIError("missing_fields")

    if keys - set(required) - set(optional):
        raise BackupAPIError("unexpected_fields")


def _worker_settings():
    worker_id = os.environ.get(
        "PSP_MANUAL_BACKUP_WORKER_ID", ""
    )

    key = os.environ.get(
        "PSP_MANUAL_BACKUP_HMAC_KEY", ""
    )

    if not re.fullmatch(
        r"[A-Za-z0-9_-]{1,64}", worker_id
    ):
        return None

    if not re.fullmatch(r"[0-9a-fA-F]{64}", key):
        return None

    return worker_id, bytes.fromhex(key)


def _authenticated_worker(path, raw):
    settings = _worker_settings()

    if settings is None:
        raise BackupAPIError(
            "worker_service_unavailable", 503
        )

    worker_id, key = settings

    timestamp = request.headers.get(
        "X-PSP-Backup-Timestamp", ""
    )

    signature = request.headers.get(
        "X-PSP-Backup-Signature", ""
    )

    if not re.fullmatch(r"[0-9]{10}", timestamp):
        raise BackupAPIError("invalid_worker_signature", 401)

    if not re.fullmatch(r"[0-9a-f]{64}", signature):
        raise BackupAPIError("invalid_worker_signature", 401)

    if abs(int(time.time()) - int(timestamp)) > (
        SIGNATURE_WINDOW_SECONDS
    ):
        raise BackupAPIError("worker_signature_expired", 401)

    message = (
        f"v1\nPOST\n{path}\n{timestamp}\n".encode("ascii")
        + raw
    )

    expected = hmac.new(
        key, message, hashlib.sha256
    ).hexdigest()

    if not hmac.compare_digest(expected, signature):
        raise BackupAPIError("invalid_worker_signature", 401)

    return worker_id


def _serialize_request(record):
    if record is None:
        return None

    result = {}

    for key in (
        "id",
        "requested_by",
        "request_source",
        "requested_at",
        "expires_at",
        "status",
        "claimed_at",
        "started_at",
        "finished_at",
        "icloud_status",
        "peachvault_status",
        "failure_code",
    ):
        value = record.get(key)

        if isinstance(value, datetime):
            value = value.isoformat()
        elif key == "id" and value is not None:
            value = str(value)

        result[key] = value

    return result


def _worker_state(cur, worker_id):
    if worker_id is None:
        return {
            "configured": False,
            "online": False,
            "status": "unavailable",
            "last_seen_at": None,
            "active_request_id": None,
            "active_request_status": None,
        }

    cur.execute("""
        SELECT w.last_seen_at,
               w.worker_status,
               w.active_request_id,
               r.status,
               w.worker_version
          FROM master_admin_backup_worker_status w
          LEFT JOIN master_admin_backup_requests r
            ON r.id = w.active_request_id
         WHERE w.worker_id = %s
    """, (worker_id,))

    row = cur.fetchone()

    if row is None:
        return {
            "configured": True,
            "online": False,
            "status": "unavailable",
            "last_seen_at": None,
            "active_request_id": None,
            "active_request_status": None,
        }

    last_seen, status, active_id, active_status, version = row

    age = (
        datetime.now(timezone.utc) - last_seen
    ).total_seconds()

    online = 0 <= age <= WORKER_ONLINE_SECONDS

    return {
        "configured": True,
        "online": online,
        "status": status if online else "unavailable",
        "last_seen_at": last_seen.isoformat(),
        "active_request_id": (
            str(active_id) if active_id is not None else None
        ),
        "active_request_status": active_status,
        "worker_version": version,
    }


def register_master_admin_backup_api(
    app,
    *,
    get_connection,
    require_master_admin,
    get_admin_identity,
):
    from services.master_admin_backup_history import (
        register_system_backup_history_api,
    )

    register_system_backup_history_api(
        app,
        get_connection=get_connection,
        require_master_admin=require_master_admin,
    )

    blueprint = Blueprint(
        "master_admin_manual_backup",
        __name__,
    )

    @blueprint.after_request
    def no_cache(response):
        response.headers["Cache-Control"] = "no-store"
        return response

    def respond(action):
        try:
            payload, status = action()
            return jsonify(payload), status

        except BackupAPIError as exc:
            return jsonify({
                "success": False,
                "error": exc.code,
            }), exc.status

        except BackupRequestError as exc:
            code = str(exc)

            conflicts = {
                "backup_request_active",
                "idempotency_conflict",
                "worker_message_replayed",
                "worker_request_mismatch",
                "invalid_status_transition",
                "request_not_found",
            }

            return jsonify({
                "success": False,
                "error": code,
            }), 409 if code in conflicts else 400

        except Exception as exc:
            app.logger.error(
                "Manual backup API failure: %s",
                type(exc).__name__,
            )

            return jsonify({
                "success": False,
                "error": "backup_service_unavailable",
            }), 503

    def transaction(action):
        conn = get_connection()

        try:
            with conn:
                with conn.cursor() as cur:
                    return action(cur)
        finally:
            conn.close()

    def administrator():
        identity = get_admin_identity()

        if (
            not isinstance(identity, str)
            or not identity.strip()
            or len(identity) > 128
        ):
            raise BackupAPIError(
                "administrator_identity_unavailable", 403
            )

        return identity

    @blueprint.route(ADMIN_PATH, methods=["POST"])
    @require_master_admin
    def submit_request():

        def action():
            identity = administrator()
            data = _decode_body(_read_body())

            _fields(data, {"idempotency_key"})

            def operation(cur):
                record, created = create_backup_request(
                    cur,
                    requested_by=identity,
                    request_source="swift",
                    idempotency_key=data["idempotency_key"],
                )

                return {
                    "success": True,
                    "created": created,
                    "request": _serialize_request(record),
                }, 202 if created else 200

            return transaction(operation)

        return respond(action)

    @blueprint.route(ADMIN_PATH, methods=["GET"])
    @require_master_admin
    def read_status():

        def action():
            administrator()

            settings = _worker_settings()
            worker_id = settings[0] if settings else None

            def operation(cur):
                records = read_backup_request_history(
                    cur, limit=50
                )

                now = datetime.now(timezone.utc)
                history = []

                for record in records:
                    item = _serialize_request(record)

                    # Display overdue pending requests accurately
                    # even before the worker's next transaction.
                    if (
                        record["status"] == "pending"
                        and record["expires_at"] <= now
                    ):
                        item["expiration_due"] = True

                    history.append(item)

                return {
                    "success": True,
                    "worker": _worker_state(cur, worker_id),
                    "requests": history,
                }, 200

            return transaction(operation)

        return respond(action)

    @blueprint.route(POLL_PATH, methods=["POST"])
    def worker_poll():

        def action():
            raw = _read_body()

            worker_id = _authenticated_worker(
                POLL_PATH, raw
            )

            data = _decode_body(raw)

            _fields(data, {
                "worker_version",
                "sequence",
                "ready",
            })

            def operation(cur):
                claimed = poll_backup_worker(
                    cur,
                    worker_id=worker_id,
                    worker_version=data["worker_version"],
                    sequence=data["sequence"],
                    ready=data["ready"],
                )

                return {
                    "success": True,
                    "request": _serialize_request(claimed),
                    "worker": _worker_state(cur, worker_id),
                }, 200

            return transaction(operation)

        return respond(action)

    @blueprint.route(RESULT_PATH, methods=["POST"])
    def worker_result():

        def action():
            raw = _read_body()

            worker_id = _authenticated_worker(
                RESULT_PATH, raw
            )

            data = _decode_body(raw)

            _fields(
                data,
                {
                    "worker_version",
                    "sequence",
                    "request_id",
                    "status",
                },
                {
                    "icloud_status",
                    "peachvault_status",
                    "failure_code",
                },
            )

            def operation(cur):
                record = report_backup_execution(
                    cur,
                    worker_id=worker_id,
                    **data,
                )

                return {
                    "success": True,
                    "request": _serialize_request(record),
                }, 200

            return transaction(operation)

        return respond(action)

    app.register_blueprint(blueprint)
