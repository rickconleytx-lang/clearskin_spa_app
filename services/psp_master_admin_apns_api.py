"""Authenticated Master Admin APNs API blueprint.

Not registered with the Production application until explicitly wired.

The caller must inject the existing Master Admin authentication
decorator and PostgreSQL connection factory.
"""

import os

from services.psp_master_admin_apns_environment import (
    configured_apns_scope,
)

from services.psp_master_admin_apns_preferences import (
    get_push_preferences,
    set_push_preference,
)

from services.psp_master_admin_session_authorization import (
    lock_authorized_session,
)

from flask import Blueprint, g, jsonify, request

from services.psp_master_admin_apns_tokens import (
    APNsConfigurationError,
    APNsTokenError,
    APNsTokenVault,
)
from services.psp_master_admin_apns_registration import (
    APNsRegistrationError,
    APNsPushDisabledError,
    disable_device,
    get_device_registration_status,
    register_device,
)


def create_master_admin_apns_blueprint(
    *,
    auth_required,
    connection_factory,
    session_inactivity_minutes,
    audit_log=None,
):
    if not callable(auth_required) or not callable(connection_factory):
        raise TypeError("Authenticated API dependencies required.")

    if (
        type(session_inactivity_minutes) is not int
        or session_inactivity_minutes <= 0
    ):
        raise ValueError("Valid session inactivity limit required")

    bp = Blueprint(
        "psp_master_admin_apns",
        __name__,
        url_prefix="/api/master-admin/apns",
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

    def api_environment():
        scope = configured_apns_scope()
        if scope is None:
            raise APNsConfigurationError(
                "APNs API environment is not configured."
            )
        return scope[0]

    def apns_environment():
        scope = configured_apns_scope()
        if scope is None:
            raise APNsConfigurationError(
                "APNs provider environment is not configured."
            )
        return scope[1]

    def vault():
        return APNsTokenVault(
            os.environ.get("PSP_APNS_TOKEN_ENCRYPTION_KEY", ""),
            os.environ.get("PSP_APNS_TOKEN_FINGERPRINT_KEY", ""),
        )

    def authenticated_identity():
        context = g.master_admin_api

        if context.get("role") != "master_admin":
            raise APNsRegistrationError(
                "Master Admin authorization required."
            )

        return (
            context["master_admin_user_id"],
            context["master_admin_api_session_id"],
        )

    def execute_transaction(
        *,
        operation,
        user_id,
        session_id,
        account_write=False,
    ):
        if (
            type(user_id) is not int
            or not 0 < user_id <= 2147483647
            or type(session_id) is not int
            or not 0 < session_id <= 9223372036854775807
        ):
            return None, "session_invalid"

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
                **(
                    {"account_write": True}
                    if account_write else {}
                ),
            ):
                conn.rollback()
                return None, "session_invalid"

            result = operation(cur)

            conn.commit()
            return result, None

        except APNsRegistrationError as exc:
            if conn is not None:
                try:
                    conn.rollback()
                except Exception:
                    pass
            if isinstance(exc, APNsPushDisabledError):
                return None, "push_preference_disabled"

            return None, "conflict"

        except Exception as exc:
            if conn is not None:
                try:
                    conn.rollback()
                except Exception:
                    pass

            # PostgreSQL unique violation, including a concurrent
            # registration race. Do not expose the SQL error.
            if getattr(exc, "pgcode", None) == "23505":
                return None, "conflict"

            return None, "storage_unavailable"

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

    @bp.route("/devices", methods=["POST"])
    @auth_required
    def register_apns_device():
        if request.content_length is not None \
                and request.content_length > 10000:
            return error("invalid_request", 413)

        payload = request.get_json(silent=True)

        required = {
            "installation_id",
            "device_token",
            "consent",
        }

        if not isinstance(payload, dict) \
                or set(payload) != required:
            return error("invalid_request", 400)

        try:
            user_id, session_id = authenticated_identity()
            environment = api_environment()
            provider_environment = apns_environment()
            token_vault = vault()

            # Validate and encrypt before opening a transaction.
            # Registration service will perform its own checks.
            if payload["consent"] is not True:
                return error("consent_required", 400)

            protected = token_vault.protect(
                device_token=payload["device_token"],
                installation_id=payload["installation_id"],
                api_environment=environment,
                apns_environment=provider_environment,
            )

        except (APNsTokenError, APNsRegistrationError):
            return error("invalid_registration", 400)

        except APNsConfigurationError:
            return error("apns_not_configured", 503)

        result, failure = execute_transaction(
            user_id=user_id,
            session_id=session_id,
            operation=lambda cur: register_device(
                cur=cur,
                vault=token_vault,
                user_id=user_id,
                session_id=session_id,
                installation_id=protected["installation_id"],
                device_token=payload["device_token"],
                api_environment=environment,
                apns_environment=provider_environment,
                consent=True,
            )
        )

        if failure == "push_preference_disabled":
            return error("push_preference_disabled", 409)

        if failure == "conflict":
            return error("registration_conflict", 409)

        if failure == "session_invalid":
            return error("session_invalid", 401)

        if failure:
            return error("registration_unavailable", 503)

        return jsonify({
            "success": True,
            "device": {
                "device_id": result["device_id"],
                "push_enabled": result["push_enabled"],
            },
        }), 201

    @bp.route("/devices", methods=["DELETE"])
    @auth_required
    def disable_apns_device():
        payload = request.get_json(silent=True)

        if not isinstance(payload, dict) or \
                set(payload) != {"installation_id"}:
            return error("invalid_request", 400)

        try:
            user_id, session_id = authenticated_identity()
            environment = api_environment()

            from services.psp_master_admin_apns_tokens import (
                normalize_installation_id,
            )

            installation = normalize_installation_id(
                payload["installation_id"]
            )

        except APNsTokenError:
            return error("invalid_registration", 400)

        except APNsRegistrationError:
            return error("invalid_registration", 400)

        except APNsConfigurationError:
            return error("apns_not_configured", 503)

        result, failure = execute_transaction(
            user_id=user_id,
            session_id=session_id,
            operation=lambda cur: disable_device(
                cur=cur,
                user_id=user_id,
                installation_id=installation,
                api_environment=environment,
            )
        )

        if failure == "session_invalid":
            return error("session_invalid", 401)

        if failure:
            return error("registration_unavailable", 503)

        return jsonify({
            "success": True,
            "disabled": result,
        }), 200


    def preference_identity():
        if configured_apns_scope() is None:
            raise APNsConfigurationError(
                "Push preference API unavailable"
            )

        return authenticated_identity()

    @bp.route("/devices/status", methods=["POST"])
    @auth_required
    def read_apns_device_status():

        if (
            request.args
            or request.content_length is None
            or request.content_length <= 0
            or request.headers.get("Transfer-Encoding")
        ):
            return error("invalid_request", 400)

        if request.content_length > 1024:
            return error("invalid_request", 413)

        payload = request.get_json(silent=True)

        if (
            not isinstance(payload, dict)
            or set(payload) != {"installation_id"}
        ):
            return error("invalid_request", 400)

        try:
            # Require an explicitly authorized environment.
            user_id, session_id = preference_identity()

            environment = api_environment()
            provider_environment = apns_environment()

            from services.psp_master_admin_apns_tokens import (
                normalize_installation_id,
            )

            installation = normalize_installation_id(
                payload["installation_id"]
            )

        except APNsConfigurationError:
            return error("apns_not_configured", 503)

        except APNsTokenError:
            return error("invalid_registration", 400)

        except (APNsRegistrationError, KeyError, TypeError):
            return error("session_invalid", 401)

        result, failure = execute_transaction(
            user_id=user_id,
            session_id=session_id,
            operation=lambda cur: get_device_registration_status(
                cur=cur,
                user_id=user_id,
                session_id=session_id,
                installation_id=installation,
                api_environment=environment,
                apns_environment=provider_environment,
            ),
        )

        if failure == "session_invalid":
            return error("session_invalid", 401)

        if failure:
            return error("registration_status_unavailable", 503)

        return jsonify({
            "success": True,
            "device": result,
        }), 200


    def audit_push_preference(
        *,
        cur,
        user_id,
        setting_id,
        action,
        previous,
        requested,
    ):
        if not callable(audit_log):
            raise RuntimeError(
                "Preference audit logging unavailable"
            )

        cur.execute(
            """
            SELECT spa_id
            FROM public.users
            WHERE user_id = %s
            """,
            (user_id,),
        )

        account = cur.fetchone()

        if account is None:
            raise RuntimeError(
                "Preference audit account unavailable"
            )

        if action == "push_preference_changed":
            audit_log(
                cur=cur,
                spa_id=account[0],
                user_id=user_id,
                action_type=(
                    "master_admin_notification_settings_updated"
                ),
                table_name="master_admin_notification_settings",
                record_id=setting_id,
                old_value="true" if previous else "false",
                new_value="true" if requested else "false",
                notes=(
                    "Master Admin push preference changed "
                    "after current-password verification."
                ),
                use_clock_timestamp=True,
            )

        elif action == "password_verification_failed":
            audit_log(
                cur=cur,
                spa_id=account[0],
                user_id=user_id,
                action_type=(
                    "master_admin_notification_change_failed"
                ),
                table_name="users",
                record_id=user_id,
                notes=(
                    "Current password verification failed "
                    "during Master Admin push preference change."
                ),
                use_clock_timestamp=True,
            )

        else:
            raise RuntimeError(
                "Unexpected preference audit action"
            )

    @bp.route("/preferences", methods=["GET"])
    @auth_required
    def read_apns_preferences():
        if (
            request.args
            or request.content_length not in (None, 0)
            or request.headers.get("Transfer-Encoding")
        ):
            return error("invalid_request", 400)

        try:
            user_id, session_id = preference_identity()

        except APNsConfigurationError:
            return error("apns_not_configured", 503)

        except (APNsRegistrationError, KeyError, TypeError):
            return error("session_invalid", 401)

        result, failure = execute_transaction(
            user_id=user_id,
            session_id=session_id,
            operation=lambda cur: get_push_preferences(
                cur=cur,
                user_id=user_id,
            ),
        )

        if failure == "session_invalid":
            return error("session_invalid", 401)

        if failure:
            return error("preferences_unavailable", 503)

        return jsonify({
            "success": True,
            "preferences": result,
        }), 200

    @bp.route("/preferences", methods=["PUT"])
    @auth_required
    def update_apns_preferences():
        if (
            request.args
            or request.content_length is None
            or request.content_length <= 0
            or request.headers.get("Transfer-Encoding")
        ):
            return error("invalid_request", 400)

        if request.content_length > 8192:
            return error("invalid_request", 413)

        payload = request.get_json(silent=True)

        if (
            not isinstance(payload, dict)
            or set(payload) != {
                "push_alerts_enabled",
                "current_password",
            }
            or type(payload["push_alerts_enabled"]) is not bool
            or type(payload["current_password"]) is not str
            or len(payload["current_password"]) > 1024
        ):
            return error("invalid_request", 400)

        try:
            user_id, session_id = preference_identity()

        except APNsConfigurationError:
            return error("apns_not_configured", 503)

        except (APNsRegistrationError, KeyError, TypeError):
            return error("session_invalid", 401)

        if not callable(audit_log):
            return error("preferences_unavailable", 503)

        result, failure = execute_transaction(
            user_id=user_id,
            session_id=session_id,
            account_write=True,
            operation=lambda cur: set_push_preference(
                cur=cur,
                user_id=user_id,
                enabled=payload["push_alerts_enabled"],
                current_password=payload["current_password"],
                audit=audit_push_preference,
            ),
        )

        if failure == "session_invalid":
            return error("session_invalid", 401)

        if failure:
            return error("preferences_unavailable", 503)

        if result.get("status") == "current_password_incorrect":
            return error("current_password_incorrect", 400)

        if result.get("status") != "success":
            return error("preferences_unavailable", 503)

        return jsonify({
            "success": True,
            "changed": result["changed"],
            "preferences": result["preferences"],
        }), 200

    @bp.route("/test", methods=["POST"])
    @auth_required
    def request_apns_test():
        """Reserve an explicitly requested, device-specific test.

        This endpoint never contacts Apple and never sends
        Email or SMS notifications.
        """

        from services.psp_master_admin_apns_test import (
            apns_test_enabled,
            reserve_apns_test,
        )

        from services.psp_master_admin_apns_tokens import (
            normalize_installation_id,
        )

        if (
            request.args
            or request.content_length is None
            or request.content_length <= 0
            or request.headers.get("Transfer-Encoding")
        ):
            return error("invalid_request", 400)

        if request.content_length > 1024:
            return error("invalid_request", 413)

        payload = request.get_json(silent=True)

        if (
            not isinstance(payload, dict)
            or set(payload) != {
                "installation_id",
                "request_id",
            }
        ):
            return error("invalid_request", 400)

        if not apns_test_enabled():
            return error("apns_test_disabled", 503)

        try:
            user_id, session_id = preference_identity()

            installation = normalize_installation_id(
                payload["installation_id"]
            )

            request_id = normalize_installation_id(
                payload["request_id"]
            )

        except APNsConfigurationError:
            return error("apns_not_configured", 503)

        except APNsTokenError:
            return error("invalid_request", 400)

        except (APNsRegistrationError, KeyError, TypeError):
            return error("session_invalid", 401)

        def reserve_test_operation(cur):
            result = reserve_apns_test(
                cur=cur,
                user_id=user_id,
                session_id=session_id,
                inactivity_minutes=session_inactivity_minutes,
                installation_id=installation,
                request_id=request_id,
            )

            if not isinstance(result, dict):
                raise ValueError("Invalid test reservation result")

            status = result.get("status")

            if type(status) is not str:
                raise ValueError("Invalid test reservation status")

            if status in {"reserved", "already_reserved"}:
                for field in ("notification_id", "delivery_id"):
                    value = result.get(field)

                    if (
                        type(value) is not int
                        or not 0 < value <= 9223372036854775807
                    ):
                        raise ValueError(
                            "Invalid test reservation identifier"
                        )

                delivery_status = result.get("delivery_status")

                if (
                    type(delivery_status) is not str
                    or not delivery_status.strip()
                    or (
                        status == "reserved"
                        and delivery_status != "pending"
                    )
                ):
                    raise ValueError(
                        "Invalid test delivery status"
                    )

            elif status not in {
                "disabled",
                "session_invalid",
                "device_unavailable",
                "test_already_pending",
                "cooldown_active",
            }:
                raise ValueError("Unexpected test reservation status")

            return result

        result, failure = execute_transaction(
            user_id=user_id,
            session_id=session_id,
            account_write=True,
            operation=reserve_test_operation,
        )

        if failure == "session_invalid":
            return error("session_invalid", 401)

        if failure or not isinstance(result, dict):
            return error("apns_test_unavailable", 503)

        status = result.get("status")

        if status == "disabled":
            return error("apns_test_disabled", 503)

        if status == "session_invalid":
            return error("session_invalid", 401)

        if status == "device_unavailable":
            return error("device_unavailable", 409)

        if status == "test_already_pending":
            return error("test_already_pending", 409)

        if status == "cooldown_active":
            return error("test_cooldown_active", 429)

        if status not in {"reserved", "already_reserved"}:
            return error("apns_test_unavailable", 503)

        return jsonify({
            "success": True,
            "status": status,
            "notification_id": result["notification_id"],
            "delivery_id": result["delivery_id"],
            "delivery_status": result["delivery_status"],
        }), 202 if status == "reserved" else 200


    return bp
