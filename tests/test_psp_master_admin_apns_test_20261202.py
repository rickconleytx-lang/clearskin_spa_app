"""Offline authorization tests for dedicated APNs test requests."""

import os
import unittest
import uuid

from unittest.mock import MagicMock, patch

from services import psp_master_admin_apns_test as service


class APNsTestReservationTests(unittest.TestCase):

    def setUp(self):
        self.installation = str(uuid.uuid4())
        self.request_id = str(uuid.uuid4())
        self.cur = MagicMock()

        self.args = {
            "cur": self.cur,
            "user_id": 12,
            "session_id": 34,
            "inactivity_minutes": 30,
            "installation_id": self.installation,
            "request_id": self.request_id,
        }

        self.start_patch(
            patch.dict(
                os.environ,
                {
                    "PSP_APNS_API_ENVIRONMENT": "local",
                    "PSP_APNS_ENVIRONMENT": "development",
                    "PSP_APNS_TEST_ENABLED": "1",
                    "PSP_APNS_ENQUEUE_ENABLED": "0",
                    "PSP_APNS_TRANSPORT_ENABLED": "0",
                    "PSP_APNS_WORKER_ENABLED": "0",
                },
                clear=True,
            )
        )

        self.start_patch(
            patch(
                "socket.socket.connect",
                side_effect=AssertionError(
                    "Real network connection prohibited"
                ),
            )
        )

        self.start_patch(
            patch(
                "socket.socket.connect_ex",
                side_effect=AssertionError(
                    "Real network connection prohibited"
                ),
            )
        )

        self.session = self.start_patch(
            patch.object(
                service,
                "lock_authorized_session",
                return_value=True,
            )
        )

        self.candidates = self.start_patch(
            patch.object(
                service,
                "select_test_authorized_devices",
                return_value=[
                    {
                        "installation_id": self.installation,
                        "device_id": 56,
                    }
                ],
            )
        )

        self.cur.fetchall.return_value = []

        self.cur.fetchone.side_effect = [
            (56,),
            (False,),
            (False,),
            (78,),
            (90,),
        ]

    def start_patch(self, patcher):
        value = patcher.start()
        self.addCleanup(patcher.stop)
        return value

    def reserve(self, **changes):
        args = dict(self.args)
        args.update(changes)
        return service.reserve_apns_test(**args)

    def sql_statements(self):
        return [
            call.args[0]
            for call in self.cur.execute.call_args_list
        ]

    def assert_no_insert(self):
        self.assertFalse(
            any(
                "INSERT INTO" in sql.upper()
                for sql in self.sql_statements()
            )
        )

    def test_disabled_by_default(self):
        os.environ.pop("PSP_APNS_TEST_ENABLED", None)

        self.assertEqual(
            self.reserve(),
            {"status": "disabled"},
        )

        self.cur.execute.assert_not_called()

    def test_disabled_explicitly(self):
        os.environ["PSP_APNS_TEST_ENABLED"] = "0"

        self.assertEqual(
            self.reserve()["status"],
            "disabled",
        )

        self.cur.execute.assert_not_called()

    def test_live_requires_live_activation(self):
        os.environ["PSP_APNS_API_ENVIRONMENT"] = "live"
        os.environ["PSP_APNS_ENVIRONMENT"] = "production"
        os.environ["PSP_APNS_LIVE_ENABLED"] = "0"

        self.assertFalse(service.apns_test_enabled())

    def test_invalid_session(self):
        self.session.return_value = False

        self.assertEqual(
            self.reserve()["status"],
            "session_invalid",
        )

        self.candidates.assert_not_called()
        self.cur.execute.assert_not_called()

    def test_no_authorized_device(self):
        self.candidates.return_value = []

        self.assertEqual(
            self.reserve()["status"],
            "device_unavailable",
        )

        self.assert_no_insert()

    def test_other_installation_rejected(self):
        self.candidates.return_value = [
            {
                "installation_id": str(uuid.uuid4()),
                "device_id": 56,
            }
        ]

        self.assertEqual(
            self.reserve()["status"],
            "device_unavailable",
        )

        self.assert_no_insert()

    def test_other_session_rejected(self):
        self.cur.fetchone.side_effect = [None]

        self.assertEqual(
            self.reserve()["status"],
            "device_unavailable",
        )

        self.assert_no_insert()

    def test_duplicate_request_is_idempotent(self):
        self.cur.fetchall.return_value = [
            (78, 90, 56, "accepted")
        ]

        self.assertEqual(
            self.reserve(),
            {
                "status": "already_reserved",
                "notification_id": 78,
                "delivery_id": 90,
                "delivery_status": "accepted",
            },
        )

        self.assert_no_insert()

    def test_duplicate_request_other_device_rejected(self):
        self.cur.fetchall.return_value = [
            (78, 90, 999, "accepted")
        ]

        with self.assertRaises(service.APNsTestError):
            self.reserve()

        self.assert_no_insert()

    def test_outstanding_test_blocks_new_request(self):
        self.cur.fetchone.side_effect = [
            (56,),
            (True,),
        ]

        self.assertEqual(
            self.reserve()["status"],
            "test_already_pending",
        )

        self.assert_no_insert()

    def test_cooldown_blocks_new_request(self):
        self.cur.fetchone.side_effect = [
            (56,),
            (False,),
            (True,),
        ]

        self.assertEqual(
            self.reserve()["status"],
            "cooldown_active",
        )

        self.assert_no_insert()

    def test_invalid_user_identifier(self):
        with self.assertRaises(service.APNsTestError):
            self.reserve(user_id=True)

        self.cur.execute.assert_not_called()

    def test_valid_test_reserves_exactly_one_delivery(self):
        result = self.reserve()

        self.assertEqual(
            result,
            {
                "status": "reserved",
                "notification_id": 78,
                "delivery_id": 90,
                "delivery_status": "pending",
            },
        )

        inserts = [
            call
            for call in self.cur.execute.call_args_list
            if "INSERT INTO" in call.args[0].upper()
        ]

        self.assertEqual(len(inserts), 2)

        event_sql = inserts[0].args[0]
        event_params = inserts[0].args[1]

        self.assertIn(
            "public.master_admin_alert_events",
            event_sql,
        )

        self.assertIn("'INFO'", event_sql)
        self.assertIn("'APNS_TEST'", event_sql)
        self.assertIn("push_test", event_params)

        self.assertIn(
            "master_admin_apns_push_test",
            event_params,
        )

        self.assertIn(
            "Peach Suite Pro Test Notification",
            event_params,
        )

        self.assertIn(
            "public.master_admin_apns_deliveries",
            inserts[1].args[0],
        )

        self.assertEqual(
            inserts[1].args[1],
            (78, 56),
        )

        self.session.assert_called_once_with(
            cur=self.cur,
            user_id=12,
            session_id=34,
            inactivity_minutes=30,
            account_write=True,
        )

        self.assertFalse(
            any(
                "INSERT INTO public.master_admin_alert_deliveries"
                in sql
                for sql in self.sql_statements()
            )
        )



    def test_expiration_fresh_boolean_result(self):
        cur = MagicMock()
        cur.fetchone.return_value = (True,)

        self.assertIs(
            service.test_delivery_is_fresh(
                cur=cur, delivery_id=90
            ),
            True,
        )

        cur.execute.assert_called_once()


    def test_expiration_missing_or_malformed_results(self):
        invalid_results = [
            None,
            (),
            (False,),
            (None,),
            (1,),
            (1.0,),
            ("true",),
            ("True",),
            [True],
            (True, True),
            {"fresh": True},
            True,
        ]

        for result in invalid_results:
            with self.subTest(result=result):
                cur = MagicMock()
                cur.fetchone.return_value = result

                self.assertIs(
                    service.test_delivery_is_fresh(
                        cur=cur, delivery_id=90
                    ),
                    False,
                )


    def test_expiration_invalid_delivery_identifiers(self):
        for delivery_id in (
            None,
            True,
            False,
            0,
            -1,
            "90",
            90.0,
            9223372036854775808,
        ):
            with self.subTest(delivery_id=delivery_id):
                cur = MagicMock()

                with self.assertRaises(service.APNsTestError):
                    service.test_delivery_is_fresh(
                        cur=cur,
                        delivery_id=delivery_id,
                    )

                cur.execute.assert_not_called()


    def test_expiration_freshness_sql_contract(self):
        cur = MagicMock()
        cur.fetchone.return_value = (True,)

        service.test_delivery_is_fresh(
            cur=cur, delivery_id=90
        )

        sql, params = cur.execute.call_args.args
        sql = " ".join(sql.split())

        self.assertEqual(
            service.TEST_EXPIRATION_SECONDS, 300
        )

        self.assertEqual(
            params,
            (
                90,
                "push_test",
                "master_admin_apns_push_test",
                300,
            ),
        )

        for clause in (
            "SELECT EXISTS",
            "l.master_admin_apns_delivery_id = %s",
            "e.alert_category = %s",
            "e.source_related_type = %s",
            "e.reserved_at > clock_timestamp()",
            "(%s * INTERVAL '1 second')",
        ):
            self.assertIn(clause, sql)


    def test_expiration_cleanup_sql_security_contract(self):
        cur = MagicMock()

        service.expire_pending_tests(
            cur=cur,
            user_id=12,
            scope=("local", "development"),
        )

        cur.execute.assert_called_once()
        sql, params = cur.execute.call_args.args
        sql = " ".join(sql.split())

        self.assertEqual(
            params,
            (
                12,
                "local",
                "development",
                service.BUNDLE_IDENTIFIER,
                "push_test",
                "master_admin_apns_push_test",
                300,
            ),
        )

        for clause in (
            "UPDATE public.master_admin_apns_deliveries l",
            "status = 'skipped'",
            "provider_reason = 'TestExpired'",
            "finalized_at = clock_timestamp()",
            "updated_at = clock_timestamp()",
            "l.master_admin_alert_event_id = e.master_admin_alert_event_id",
            "l.master_admin_apns_device_id = d.master_admin_apns_device_id",
            "e.master_admin_user_id = %s",
            "d.master_admin_user_id = e.master_admin_user_id",
            "d.api_environment = %s",
            "d.apns_environment = %s",
            "d.bundle_identifier = %s",
            "e.alert_category = %s",
            "e.source_related_type = %s",
            "l.status = 'pending'",
            "l.attempt_count = 0",
            "e.reserved_at <= clock_timestamp()",
            "(%s * INTERVAL '1 second')",
        ):
            self.assertIn(clause, sql)

        self.assertNotIn("DELETE FROM", sql)
        self.assertNotIn("INSERT INTO", sql)


    def test_expiration_replay_preserves_terminal_delivery(self):
        self.cur.fetchall.return_value = [
            (78, 90, 56, "skipped")
        ]

        self.assertEqual(
            self.reserve(),
            {
                "status": "already_reserved",
                "notification_id": 78,
                "delivery_id": 90,
                "delivery_status": "skipped",
            },
        )

        statements = [
            " ".join(sql.split())
            for sql in self.sql_statements()
        ]

        cleanup_index = next(
            i for i, sql in enumerate(statements)
            if "provider_reason = 'TestExpired'" in sql
        )

        replay_index = next(
            i for i, sql in enumerate(statements)
            if "e.fingerprint = %s" in sql
        )

        self.assertLess(cleanup_index, replay_index)
        self.assert_no_insert()


    def test_expiration_cleanup_precedes_new_reservation(self):
        self.assertEqual(
            self.reserve()["status"],
            "reserved",
        )

        statements = [
            " ".join(sql.split())
            for sql in self.sql_statements()
        ]

        cleanup_index = next(
            i for i, sql in enumerate(statements)
            if "provider_reason = 'TestExpired'" in sql
        )

        pending_index = next(
            i for i, sql in enumerate(statements)
            if "l.status IN ('pending', 'attempting')" in sql
        )

        cooldown_index = next(
            i for i, sql in enumerate(statements)
            if "SELECT EXISTS" in sql
            and "reserved_at >" in sql
        )

        insert_index = next(
            i for i, sql in enumerate(statements)
            if "INSERT INTO" in sql
        )

        self.assertLess(cleanup_index, pending_index)
        self.assertLess(pending_index, cooldown_index)
        self.assertLess(cooldown_index, insert_index)


class APNsTestWorkerSelectionTests(unittest.TestCase):

    def verify_selection(self, scope, enabled):
        from services import (
            psp_master_admin_apns_worker as worker,
        )

        environment = {
            "PSP_APNS_API_ENVIRONMENT": scope[0],
            "PSP_APNS_ENVIRONMENT": scope[1],
            "PSP_APNS_LIVE_ENABLED": "1",
            "PSP_APNS_TEST_ENABLED": "1" if enabled else "0",
        }

        cur = MagicMock()
        cur.fetchall.return_value = []

        with patch.dict(
            os.environ, environment, clear=True
        ):
            result = worker._select_pending(
                cur, 1, scope
            )

        self.assertEqual(result, [])

        cur.execute.assert_called_once()

        sql, params = cur.execute.call_args.args

        self.assertEqual(
            params,
            (
                *scope,
                worker.BUNDLE_IDENTIFIER,
                enabled,
                300,
                1,
            ),
        )

        normalized = " ".join(sql.split())

        self.assertIn(
            "e.alert_category <> 'push_test'",
            normalized,
        )

        self.assertIn(
            "e.alert_category = 'push_test'",
            normalized,
        )

        self.assertIn(
            "'master_admin_apns_push_test' AND ( %s OR "
            "e.reserved_at <= clock_timestamp() "
            "- (%s * INTERVAL '1 second') )",
            normalized,
        )

        self.assertIn(
            "e.master_admin_user_id = d.master_admin_user_id",
            normalized,
        )

        self.assertIn(
            "l.attempt_count = 0",
            normalized,
        )

        self.assertIn("LIMIT %s", normalized)

        self.assertEqual(
            worker.TEST_EXPIRATION_SECONDS, 300
        )

        for clause in (
            "l.status = 'pending'",
            "d.api_environment = %s",
            "d.apns_environment = %s",
            "d.bundle_identifier = %s",
            "e.alert_category <> 'push_test' AND RIGHT(",
            "COALESCE(e.source_related_type, ''), 5",
            ") <> '_test'",
            "e.alert_category = 'push_test' AND "
            "e.source_related_type = "
            "'master_admin_apns_push_test'",
            "ORDER BY l.created_at, "
            "l.master_admin_apns_delivery_id",
        ):
            self.assertIn(clause, normalized)

        self.assertNotIn("FOR UPDATE", normalized)
        self.assertNotIn("UPDATE public.", normalized)
        self.assertNotIn("INSERT INTO", normalized)
        self.assertNotIn("DELETE FROM", normalized)

    def test_local_test_delivery_disabled(self):
        self.verify_selection(
            ("local", "development"), False
        )

    def test_local_test_delivery_enabled(self):
        self.verify_selection(
            ("local", "development"), True
        )

    def test_production_test_delivery_disabled(self):
        self.verify_selection(
            ("live", "production"), False
        )

    def test_production_test_delivery_enabled(self):
        self.verify_selection(
            ("live", "production"), True
        )



class APNsDedicatedAPISecurityTests(unittest.TestCase):

    def setUp(self):
        from functools import wraps
        from flask import Flask, g, jsonify, request
        from services import psp_master_admin_apns_api as api

        self.environment = patch.dict(
            os.environ,
            {
                "PSP_APNS_API_ENVIRONMENT": "local",
                "PSP_APNS_ENVIRONMENT": "development",
                "PSP_APNS_TEST_ENABLED": "1",
                "PSP_APNS_LIVE_ENABLED": "0",
                "PSP_APNS_ENQUEUE_ENABLED": "0",
                "PSP_APNS_TRANSPORT_ENABLED": "0",
                "PSP_APNS_WORKER_ENABLED": "0",
            },
            clear=True,
        )

        self.environment.start()
        self.addCleanup(self.environment.stop)

        self.cur = MagicMock()
        self.conn = MagicMock()
        self.conn.cursor.return_value = self.cur
        self.factory = MagicMock(return_value=self.conn)
        self.audit = MagicMock()

        self.identity = {
            "role": "master_admin",
            "master_admin_user_id": 12,
            "master_admin_api_session_id": 34,
        }

        authorization_patch = patch.object(
            api,
            "lock_authorized_session",
            return_value=True,
        )

        self.authorize = authorization_patch.start()
        self.addCleanup(authorization_patch.stop)

        self.valid_result = {
            "status": "reserved",
            "notification_id": 78,
            "delivery_id": 90,
            "delivery_status": "pending",
        }

        reservation_patch = patch.object(
            service,
            "reserve_apns_test",
            return_value=self.valid_result.copy(),
        )

        self.reservation = reservation_patch.start()
        self.addCleanup(reservation_patch.stop)

        def authenticate(fn):
            @wraps(fn)
            def wrapped():
                if (
                    request.headers.get("Authorization")
                    != "Bearer test-only"
                ):
                    return jsonify({
                        "success": False,
                        "error": "authentication_required",
                    }), 401

                g.master_admin_api = self.identity.copy()
                return fn()

            return wrapped

        self.app = Flask(__name__)
        self.app.config["TESTING"] = True

        self.app.register_blueprint(
            api.create_master_admin_apns_blueprint(
                auth_required=authenticate,
                connection_factory=self.factory,
                session_inactivity_minutes=30,
                audit_log=self.audit,
            )
        )

        self.client = self.app.test_client()
        self.url = "/api/master-admin/apns/test"

        self.headers = {
            "Authorization": "Bearer test-only",
        }

        self.payload = {
            "installation_id": str(uuid.uuid4()),
            "request_id": str(uuid.uuid4()),
        }

    def post(self, payload=None, authenticated=True):
        return self.client.post(
            self.url,
            json=self.payload if payload is None else payload,
            headers=self.headers if authenticated else {},
        )

    def assert_error(self, response, status, code):
        self.assertEqual(response.status_code, status)

        self.assertEqual(
            response.get_json(),
            {
                "success": False,
                "error": code,
            },
        )

        self.assertEqual(
            response.headers.get("Cache-Control"),
            "no-store",
        )

    def assert_no_storage(self):
        self.factory.assert_not_called()
        self.authorize.assert_not_called()
        self.reservation.assert_not_called()

    def test_api_authentication_required(self):
        response = self.post(authenticated=False)

        self.assert_error(
            response, 401, "authentication_required"
        )

        self.assert_no_storage()

    def test_api_non_master_admin_rejected(self):
        self.identity["role"] = "employee"

        self.assert_error(
            self.post(), 401, "session_invalid"
        )

        self.assert_no_storage()

    def test_api_invalid_payload_fields_rejected(self):
        for payload in (
            {},
            [],
            "invalid",
            {"installation_id": self.payload["installation_id"]},
            dict(self.payload, user_id=999),
            dict(self.payload, session_id=999),
            dict(self.payload, device_id=999),
            dict(self.payload, device_token="synthetic-token"),
            dict(self.payload, title="Unapproved title"),
            dict(self.payload, message="Unapproved message"),
            dict(self.payload, alert_category="security"),
            dict(self.payload, apns_environment="production"),
        ):
            with self.subTest(payload=payload):
                self.assert_error(
                    self.post(payload),
                    400,
                    "invalid_request",
                )

        self.assert_no_storage()

    def test_api_request_framing_and_size(self):
        self.assert_error(
            self.client.post(
                self.url + "?user_id=999",
                json=self.payload,
                headers=self.headers,
            ),
            400,
            "invalid_request",
        )

        self.assert_error(
            self.client.post(
                self.url,
                headers=self.headers,
            ),
            400,
            "invalid_request",
        )

        self.assert_error(
            self.client.post(
                self.url,
                data="{invalid-json",
                content_type="application/json",
                headers=self.headers,
            ),
            400,
            "invalid_request",
        )

        self.assert_error(
            self.client.post(
                self.url,
                data="x" * 1025,
                content_type="application/json",
                headers=self.headers,
            ),
            413,
            "invalid_request",
        )

        self.assert_error(
            self.client.post(
                self.url,
                json=self.payload,
                headers=dict(
                    self.headers,
                    **{"Transfer-Encoding": "chunked"}
                ),
            ),
            400,
            "invalid_request",
        )

        self.assertEqual(
            self.client.get(
                self.url,
                headers=self.headers,
            ).status_code,
            405,
        )

        self.assert_no_storage()

    def test_api_activation_controls_fail_closed(self):
        for changes in (
            {"PSP_APNS_TEST_ENABLED": "0"},
            {"PSP_APNS_TEST_ENABLED": ""},
            {"PSP_APNS_TEST_ENABLED": "true"},
            {"PSP_APNS_API_ENVIRONMENT": ""},
            {"PSP_APNS_ENVIRONMENT": "production"},
            {
                "PSP_APNS_API_ENVIRONMENT": "live",
                "PSP_APNS_ENVIRONMENT": "production",
                "PSP_APNS_LIVE_ENABLED": "0",
            },
        ):
            with self.subTest(changes=changes):
                with patch.dict(os.environ, changes):
                    self.assert_error(
                        self.post(),
                        503,
                        "apns_test_disabled",
                    )

        self.assert_no_storage()

    def test_api_invalid_uuid_rejected(self):
        for field in ("installation_id", "request_id"):
            with self.subTest(field=field):
                payload = self.payload.copy()
                payload[field] = "not-a-uuid"

                self.assert_error(
                    self.post(payload),
                    400,
                    "invalid_request",
                )

        self.assert_no_storage()

    def test_api_stale_session_rolls_back(self):
        self.authorize.return_value = False

        self.assert_error(
            self.post(), 401, "session_invalid"
        )

        self.reservation.assert_not_called()
        self.conn.commit.assert_not_called()
        self.conn.rollback.assert_called_once()
        self.cur.close.assert_called_once()
        self.conn.close.assert_called_once()

    def test_api_invalid_identity_rejected_before_storage(self):
        original = self.identity.copy()

        for field, value in (
            ("master_admin_user_id", True),
            ("master_admin_user_id", 0),
            ("master_admin_user_id", 2147483648),
            ("master_admin_api_session_id", False),
            ("master_admin_api_session_id", -1),
            ("master_admin_api_session_id", "34"),
        ):
            with self.subTest(field=field, value=value):
                self.identity = original.copy()
                self.identity[field] = value

                self.assert_error(
                    self.post(), 401, "session_invalid"
                )

        self.assert_no_storage()

    def test_api_success_uses_protected_transaction(self):
        self.reservation.return_value = dict(
            self.valid_result,
            device_token="synthetic-private-token",
            internal_detail="synthetic-private-detail",
        )

        response = self.post()

        self.assertEqual(response.status_code, 202)

        self.assertEqual(
            response.get_json(),
            dict(self.valid_result, success=True),
        )

        self.assertEqual(
            response.headers.get("Cache-Control"),
            "no-store",
        )

        self.factory.assert_called_once()

        self.authorize.assert_called_once_with(
            cur=self.cur,
            user_id=12,
            session_id=34,
            inactivity_minutes=30,
            account_write=True,
        )

        self.reservation.assert_called_once_with(
            cur=self.cur,
            user_id=12,
            session_id=34,
            inactivity_minutes=30,
            installation_id=self.payload["installation_id"],
            request_id=self.payload["request_id"],
        )

        self.assertIs(self.conn.autocommit, False)

        self.conn.commit.assert_called_once()
        self.conn.rollback.assert_not_called()
        self.cur.close.assert_called_once()
        self.conn.close.assert_called_once()
        self.audit.assert_not_called()

        self.assertNotIn(
            "synthetic-private-token",
            response.get_data(as_text=True),
        )

    def test_api_duplicate_request_returns_existing_result(self):
        self.reservation.return_value = {
            "status": "already_reserved",
            "notification_id": 78,
            "delivery_id": 90,
            "delivery_status": "skipped",
        }

        response = self.post()

        self.assertEqual(response.status_code, 200)

        self.assertEqual(
            response.get_json(),
            {
                "success": True,
                "status": "already_reserved",
                "notification_id": 78,
                "delivery_id": 90,
                "delivery_status": "skipped",
            },
        )

        self.conn.commit.assert_called_once()
        self.conn.rollback.assert_not_called()

    def test_api_expected_reservation_status_mapping(self):
        for status, http, error in (
            ("disabled", 503, "apns_test_disabled"),
            ("session_invalid", 401, "session_invalid"),
            ("device_unavailable", 409, "device_unavailable"),
            ("test_already_pending", 409, "test_already_pending"),
            ("cooldown_active", 429, "test_cooldown_active"),
        ):
            with self.subTest(status=status):
                self.conn.reset_mock()

                self.reservation.return_value = {
                    "status": status,
                    "private_detail": "synthetic-private-detail",
                }

                self.assert_error(
                    self.post(), http, error
                )

                self.conn.commit.assert_called_once()
                self.conn.rollback.assert_not_called()

    def test_api_reservation_exception_rolls_back(self):
        self.reservation.side_effect = RuntimeError(
            "Synthetic private database failure"
        )

        response = self.post()

        self.assert_error(
            response, 503, "apns_test_unavailable"
        )

        self.conn.rollback.assert_called_once()
        self.conn.commit.assert_not_called()
        self.cur.close.assert_called_once()
        self.conn.close.assert_called_once()

    def test_api_commit_failure_returns_controlled_error(self):
        self.conn.commit.side_effect = RuntimeError(
            "Synthetic commit failure"
        )

        self.assert_error(
            self.post(), 503, "apns_test_unavailable"
        )

        self.conn.commit.assert_called_once()
        self.conn.rollback.assert_called_once()
        self.cur.close.assert_called_once()
        self.conn.close.assert_called_once()

    def test_api_malformed_results_roll_back_before_commit(self):
        invalid = [
            None,
            [],
            {},
            {"status": []},
            {"status": True},
            {"status": "unknown"},
            {"status": "reserved"},
            dict(self.valid_result, notification_id=True),
            dict(self.valid_result, notification_id=0),
            dict(self.valid_result, delivery_id=-1),
            dict(self.valid_result, delivery_id="90"),
            dict(self.valid_result, delivery_id=9223372036854775808),
            dict(self.valid_result, delivery_status=None),
            dict(self.valid_result, delivery_status=[]),
            dict(self.valid_result, delivery_status=""),
            dict(self.valid_result, delivery_status="accepted"),
        ]

        for result in invalid:
            with self.subTest(result=result):
                self.conn.reset_mock()
                self.reservation.return_value = result

                self.assert_error(
                    self.post(),
                    503,
                    "apns_test_unavailable",
                )

                self.conn.commit.assert_not_called()
                self.conn.rollback.assert_called_once()
                self.conn.close.assert_called_once()



class APNsDedicatedSubmissionSecurityTests(unittest.TestCase):

    def setUp(self):
        from services import (
            psp_master_admin_apns_submission as submission,
        )

        import test_psp_master_admin_apns_submission_20261127 as fixtures

        self.submission = submission

        self.real_locked_delivery = submission._locked_delivery
        self.real_skip_expired = submission._skip_expired_test

        self.fixture = fixtures.ProtectedSubmissionTests(
            "test_submission_requires_durable_claim_and_fresh_authorization"
        )

        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()

        self.f = self.fixture

        os.environ.update({
            "PSP_APNS_TEST_ENABLED": "1",
            "PSP_APNS_ENQUEUE_ENABLED": "0",
            "PSP_APNS_WORKER_ENABLED": "0",
            "PSP_APNS_TRANSPORT_ENABLED": "0",
            "PSP_APNS_LIVE_ENABLED": "0",
        })

        self.pending = (
            55, "pending", 77, 42, "push_test", None
        )

        self.claimed = (
            55, "attempting", 77, 42,
            "push_test", self.f.request_id,
        )

        self.f.locked.side_effect = [
            self.pending,
            self.claimed,
        ]

        self.cur = (
            self.f.conn.cursor.return_value
            .__enter__.return_value
        )

        self.cur.fetchone.return_value = (True,)

        self.fresh = self.f.start_patch(
            "test_delivery_is_fresh",
            return_value=True,
        )

        self.expired = self.f.start_patch(
            "_skip_expired_test"
        )

        self.test_authorized = self.f.start_patch(
            "select_test_authorized_devices",
            wraps=service.select_test_authorized_devices,
        )

        self.account = self.start_service_patch(
            "lock_apns_delivery_account",
            return_value=True,
        )

        self.devices = self.start_service_patch(
            "select_eligible_apns_devices",
            return_value=[self.f.candidate],
        )

    def start_service_patch(self, name, **kwargs):
        patcher = patch.object(service, name, **kwargs)
        result = patcher.start()
        self.addCleanup(patcher.stop)
        return result

    def run_submission(self):
        return self.f.run_submission()

    def assert_no_transport(self):
        self.f.provider.transport.submit.assert_not_called()

    def assert_finalized(self, state, reason):
        self.f.finalize.assert_called_once_with(
            self.cur,
            55,
            str(self.f.request_id),
            state,
            reason,
        )

    def assert_skipped_without_claim(self):
        self.assertEqual(
            self.run_submission(),
            {"status": "skipped", "submitted": False},
        )

        self.f.claim.assert_not_called()
        self.f.finalize.assert_not_called()
        self.f.assert_no_send()
        self.f.conn.commit.assert_called_once()
        self.f.authorized.assert_not_called()

    def test_fresh_local_test_requires_all_authorization_checks(self):
        def send(**kwargs):
            self.f.conn.commit.assert_called_once()
            self.f.claim.assert_called_once()
            self.assertEqual(self.test_authorized.call_count, 2)
            self.assertEqual(self.fresh.call_count, 3)

            self.assertEqual(
                kwargs,
                {
                    "device_token": self.f.raw,
                    "request_id": str(self.f.request_id),
                },
            )

            return "accepted", None

        self.f.provider.transport.submit.side_effect = send

        self.assertEqual(
            self.run_submission(),
            {"status": "accepted", "submitted": True},
        )

        self.assertEqual(self.f.conn.commit.call_count, 2)
        self.assertEqual(self.account.call_count, 2)
        self.assertEqual(self.devices.call_count, 2)

        self.f.authorized.assert_not_called()
        self.f.provider.vault.reveal.assert_called_once()
        self.f.provider.transport.submit.assert_called_once()

        self.assert_finalized("accepted", None)

    def test_fresh_production_test_remains_production_scoped(self):
        os.environ.update({
            "PSP_APNS_API_ENVIRONMENT": "live",
            "PSP_APNS_ENVIRONMENT": "production",
            "PSP_APNS_LIVE_ENABLED": "1",
        })

        self.f.candidate.update(
            api_environment="live",
            apns_environment="production",
        )

        self.assertEqual(
            self.run_submission(),
            {"status": "accepted", "submitted": True},
        )

        self.assertEqual(self.test_authorized.call_count, 2)
        self.assertEqual(self.fresh.call_count, 3)

        for call in self.test_authorized.call_args_list:
            self.assertEqual(
                call.kwargs,
                {
                    "cur": self.cur,
                    "user_id": 42,
                    "api_environment": "live",
                    "apns_environment": "production",
                    "bundle_identifier":
                        self.submission.BUNDLE_IDENTIFIER,
                },
            )

        reveal = self.f.provider.vault.reveal.call_args.kwargs

        self.assertEqual(reveal["api_environment"], "live")
        self.assertEqual(reveal["apns_environment"], "production")

        self.f.authorized.assert_not_called()
        self.f.provider.transport.submit.assert_called_once()

        self.assert_finalized("accepted", None)

    def test_expired_before_claim_never_reveals_or_transmits(self):
        self.fresh.return_value = False

        self.assert_skipped_without_claim()

        self.expired.assert_called_once_with(self.cur, 55)
        self.f.skip.assert_not_called()
        self.test_authorized.assert_not_called()
        self.fresh.assert_called_once_with(
            cur=self.cur, delivery_id=55
        )

    def test_expired_after_claim_never_reveals_or_transmits(self):
        self.fresh.side_effect = [True, False]

        self.assertEqual(
            self.run_submission(),
            {"status": "uncertain", "submitted": False},
        )

        self.f.claim.assert_called_once()
        self.f.assert_no_send()
        self.expired.assert_not_called()
        self.assertEqual(self.f.conn.commit.call_count, 2)

        self.assert_finalized("uncertain", "TestExpired")

    def test_expiration_during_token_verification_blocks_transport(self):
        self.fresh.side_effect = [True, True, False]

        self.assertEqual(
            self.run_submission(),
            {"status": "uncertain", "submitted": False},
        )

        self.f.claim.assert_called_once()
        self.f.provider.vault.reveal.assert_called_once()
        self.assert_no_transport()

        self.assertEqual(self.fresh.call_count, 3)
        self.assertEqual(self.f.conn.commit.call_count, 2)

        self.assert_finalized("uncertain", "TestExpired")

    def test_test_activation_disabled_before_claim(self):
        os.environ["PSP_APNS_TEST_ENABLED"] = "0"

        self.assert_skipped_without_claim()

        self.f.skip.assert_called_once_with(self.cur, 55)
        self.account.assert_not_called()
        self.devices.assert_not_called()

    def test_test_activation_withdrawn_after_claim(self):
        def commit():
            os.environ["PSP_APNS_TEST_ENABLED"] = "0"

        self.f.conn.commit.side_effect = commit

        self.assertEqual(
            self.run_submission(),
            {"status": "uncertain", "submitted": False},
        )

        self.f.assert_no_send()
        self.f.claim.assert_called_once()
        self.assertEqual(self.test_authorized.call_count, 2)

        self.assert_finalized(
            "uncertain", "AuthorizationWithdrawn"
        )

    def test_account_push_consent_disabled_before_claim(self):
        self.cur.fetchone.return_value = (False,)

        self.assert_skipped_without_claim()

        self.f.skip.assert_called_once_with(self.cur, 55)
        self.devices.assert_not_called()

    def test_account_push_consent_withdrawn_after_claim(self):
        self.cur.fetchone.side_effect = [
            (True,),
            (False,),
        ]

        self.assertEqual(
            self.run_submission(),
            {"status": "uncertain", "submitted": False},
        )

        self.f.assert_no_send()
        self.f.claim.assert_called_once()
        self.assertEqual(self.devices.call_count, 1)

        self.assert_finalized(
            "uncertain", "AuthorizationWithdrawn"
        )

    def test_other_device_never_authorizes_target_delivery(self):
        other = dict(self.f.candidate, device_id=999)
        self.devices.return_value = [other]

        self.assert_skipped_without_claim()

        self.f.skip.assert_called_once_with(self.cur, 55)

    def test_device_revocation_after_claim_blocks_transport(self):
        self.devices.side_effect = [
            [self.f.candidate],
            [],
        ]

        self.assertEqual(
            self.run_submission(),
            {"status": "uncertain", "submitted": False},
        )

        self.f.assert_no_send()
        self.f.claim.assert_called_once()

        self.assert_finalized(
            "uncertain", "AuthorizationWithdrawn"
        )

    def test_previous_attempt_or_terminal_delivery_never_retries(self):
        for state in (
            "attempting",
            "accepted",
            "rejected",
            "uncertain",
            "skipped",
        ):
            with self.subTest(state=state):
                self.f.locked.side_effect = [
                    (
                        55, state, 77, 42,
                        "push_test", self.f.request_id,
                    )
                ]

                self.assertEqual(
                    self.run_submission(),
                    {
                        "status": "not_pending",
                        "submitted": False,
                    },
                )

        self.f.claim.assert_not_called()
        self.f.conn.commit.assert_not_called()
        self.test_authorized.assert_not_called()
        self.fresh.assert_not_called()
        self.f.assert_no_send()

    def test_candidate_scope_mismatch_fails_closed(self):
        self.f.candidate["apns_environment"] = "production"

        with self.assertRaises(
            self.submission.APNsSubmissionError
        ):
            self.run_submission()

        self.f.claim.assert_not_called()
        self.f.conn.commit.assert_not_called()
        self.f.conn.rollback.assert_called_once()
        self.f.assert_no_send()

    def test_expired_skip_sql_preserves_attempt_history(self):
        cur = MagicMock()
        cur.fetchone.return_value = (55,)

        self.real_skip_expired(cur, 55)

        cur.execute.assert_called_once()

        sql, params = cur.execute.call_args.args
        sql = " ".join(sql.split())

        self.assertEqual(params, (55,))

        for clause in (
            "UPDATE public.master_admin_apns_deliveries",
            "status = 'skipped'",
            "provider_reason = 'TestExpired'",
            "finalized_at = clock_timestamp()",
            "master_admin_apns_delivery_id = %s",
            "AND status = 'pending'",
            "AND attempt_count = 0",
            "RETURNING master_admin_apns_delivery_id",
        ):
            self.assertIn(clause, sql)

        self.assertNotIn("SET attempt_count", sql)
        self.assertNotIn("request_apns_id =", sql)
        self.assertNotIn("attempted_at =", sql)
        self.assertNotIn("DELETE FROM", sql)

    def test_locked_delivery_requires_exact_test_category_and_source(self):
        cur = MagicMock()

        with patch.object(
            self.submission,
            "_lock_delivery_record",
            return_value=self.pending,
        ):
            cur.fetchone.return_value = None

            self.assertIsNone(
                self.real_locked_delivery(
                    cur,
                    55,
                    ("local", "development"),
                )
            )

            sql, params = cur.execute.call_args.args
            sql = " ".join(sql.split())

            self.assertEqual(
                params,
                (
                    55, 77, 42,
                    "local", "development",
                    self.submission.BUNDLE_IDENTIFIER,
                ),
            )

            for clause in (
                "e.master_admin_user_id = d.master_admin_user_id",
                "d.api_environment = %s",
                "d.apns_environment = %s",
                "d.bundle_identifier = %s",
                "e.alert_category <> 'push_test'",
                "e.alert_category = 'push_test' AND "
                "e.source_related_type = "
                "'master_admin_apns_push_test'",
                ") <> '_test'",
                "FOR UPDATE OF d",
            ):
                self.assertIn(clause, sql)

            cur.fetchone.return_value = (77,)

            self.assertEqual(
                self.real_locked_delivery(
                    cur,
                    55,
                    ("local", "development"),
                ),
                self.pending,
            )

    def test_operational_notification_never_uses_test_authorization(self):
        self.f.locked.side_effect = [
            self.f.pending,
            self.f.claimed,
        ]

        os.environ["PSP_APNS_TEST_ENABLED"] = "0"

        self.assertEqual(
            self.run_submission(),
            {"status": "accepted", "submitted": True},
        )

        self.assertEqual(self.f.authorized.call_count, 2)
        self.test_authorized.assert_not_called()
        self.fresh.assert_not_called()
        self.expired.assert_not_called()
        self.f.provider.transport.submit.assert_called_once()

    def test_final_freshness_storage_failure_prevents_transport(self):
        self.fresh.side_effect = [
            True,
            True,
            RuntimeError("synthetic freshness database failure"),
        ]

        with self.assertRaises(
            self.submission.APNsSubmissionError
        ):
            self.run_submission()

        self.f.claim.assert_called_once()
        self.f.provider.vault.reveal.assert_called_once()

        self.assert_no_transport()

        self.f.conn.commit.assert_called_once()
        self.f.conn.rollback.assert_called_once()
        self.f.finalize.assert_not_called()




# Protected single-delivery execution security contracts.

import os as targeted_os
import unittest as targeted_unittest
from unittest.mock import (
    MagicMock as TargetedMock,
    patch as targeted_patch,
)

from services import (
    psp_master_admin_apns_submission as targeted_submission,
)

import test_psp_master_admin_apns_submission_20261127 as targeted_fixtures


class APNsTargetedSubmissionTests(
    targeted_unittest.TestCase
):

    TARGET = (42, 123, 77)

    def setUp(self):
        self.f = targeted_fixtures.ProtectedSubmissionTests(
            "test_submission_requires_durable_claim_and_fresh_authorization"
        )

        self.addCleanup(self.f.doCleanups)
        self.f.setUp()

        environment = targeted_patch.dict(
            targeted_os.environ,
            {
                "PSP_APNS_TEST_ENABLED": "1",
                "PSP_APNS_ENQUEUE_ENABLED": "0",
                "PSP_APNS_WORKER_ENABLED": "0",
                "PSP_APNS_TRANSPORT_ENABLED": "1",
            },
        )

        environment.start()
        self.addCleanup(environment.stop)

        self.pending = (
            55, "pending", 77, 42, "push_test", None
        )

        self.claimed = (
            55, "attempting", 77, 42,
            "push_test", self.f.request_id,
        )

        self.f.locked.side_effect = [
            self.pending,
            self.claimed,
        ]

        self.cur = (
            self.f.conn.cursor.return_value
            .__enter__.return_value
        )

        self.cur.fetchone.return_value = (123,)

        self.candidate = self.f.start_patch(
            "_candidate",
            return_value=self.f.candidate,
        )

        self.fresh = self.f.start_patch(
            "test_delivery_is_fresh",
            return_value=True,
        )

        self.expire = self.f.start_patch(
            "_skip_expired_test"
        )

    def run_targeted(self, target=TARGET):
        return targeted_submission.submit_apns_delivery(
            connection_factory=self.f.factory,
            provider=self.f.provider,
            delivery_id=55,
            test_target=target,
        )

    def assert_unclaimed(self):
        self.f.claim.assert_not_called()
        self.f.skip.assert_not_called()
        self.expire.assert_not_called()
        self.f.finalize.assert_not_called()
        self.f.conn.commit.assert_not_called()
        self.f.assert_no_send()

    def test_targeted_gate_requires_explicit_controls(self):
        self.assertTrue(
            targeted_submission.targeted_test_enabled()
        )

        for name, value in (
            ("PSP_APNS_TEST_ENABLED", "0"),
            ("PSP_APNS_TEST_ENABLED", ""),
            ("PSP_APNS_ENQUEUE_ENABLED", "1"),
            ("PSP_APNS_ENQUEUE_ENABLED", ""),
            ("PSP_APNS_WORKER_ENABLED", "1"),
            ("PSP_APNS_WORKER_ENABLED", ""),
            ("PSP_APNS_API_ENVIRONMENT", ""),
        ):
            with self.subTest(name=name, value=value):
                with targeted_patch.dict(
                    targeted_os.environ,
                    {name: value},
                ):
                    self.assertEqual(
                        self.run_targeted(),
                        {
                            "status": "disabled",
                            "submitted": False,
                        },
                    )

        self.f.factory.assert_not_called()
        self.assert_unclaimed()

    def test_targeted_transport_disabled(self):
        self.f.enabled.return_value = False

        self.assertEqual(
            self.run_targeted(),
            {"status": "disabled", "submitted": False},
        )

        self.f.factory.assert_not_called()
        self.assert_unclaimed()

    def test_targeted_invalid_identity_rejected_before_storage(self):
        for target in (
            (),
            (42, 123),
            [42, 123, 77],
            (True, 123, 77),
            (42, False, 77),
            (42, 123, True),
            (0, 123, 77),
            (2147483648, 123, 77),
            (42, 0, 77),
            (42, 123, -1),
            (42, 9223372036854775808, 77),
            (42, "123", 77),
        ):
            with self.subTest(target=target):
                with self.assertRaises(
                    targeted_submission.APNsSubmissionError
                ):
                    self.run_targeted(target)

        self.f.factory.assert_not_called()
        self.assert_unclaimed()

    def test_targeted_operational_delivery_rejected(self):
        self.f.locked.side_effect = [
            (55, "pending", 77, 42, "security", None)
        ]

        self.assertEqual(
            self.run_targeted(),
            {"status": "not_found", "submitted": False},
        )

        self.candidate.assert_not_called()
        self.assert_unclaimed()

    def test_targeted_wrong_owner_or_device_rejected(self):
        for target in (
            (43, 123, 77),
            (42, 123, 78),
        ):
            self.f.locked.side_effect = [self.pending]

            with self.subTest(target=target):
                self.assertEqual(
                    self.run_targeted(target),
                    {
                        "status": "not_found",
                        "submitted": False,
                    },
                )

        self.cur.execute.assert_not_called()
        self.candidate.assert_not_called()
        self.assert_unclaimed()

    def test_targeted_wrong_event_or_source_rejected(self):
        self.cur.fetchone.return_value = None

        self.assertEqual(
            self.run_targeted(),
            {"status": "not_found", "submitted": False},
        )

        self.candidate.assert_not_called()
        self.assert_unclaimed()

    def test_targeted_exact_identity_sql_contract(self):
        cur = TargetedMock()
        cur.fetchone.return_value = (123,)

        self.assertIs(
            targeted_submission._matches_test_target(
                cur, self.pending, self.TARGET
            ),
            True,
        )

        sql, params = cur.execute.call_args.args
        sql = " ".join(sql.split())

        self.assertEqual(params, (55, 123, 77, 42))

        for fragment in (
            "l.master_admin_apns_delivery_id = %s",
            "l.master_admin_alert_event_id = %s",
            "l.master_admin_apns_device_id = %s",
            "e.master_admin_user_id = %s",
            "e.alert_category = 'push_test'",
            "e.source_related_type = 'master_admin_apns_push_test'",
        ):
            self.assertIn(fragment, sql)

        for invalid in (
            None, (), (124,), (True,), ("123",),
            (123, 124),
        ):
            cur.fetchone.return_value = invalid

            self.assertIs(
                targeted_submission._matches_test_target(
                    cur, self.pending, self.TARGET
                ),
                False,
            )

    def test_targeted_identity_checked_again_after_claim(self):
        self.cur.fetchone.side_effect = [
            (123,),
            None,
        ]

        with self.assertRaises(
            targeted_submission.APNsSubmissionError
        ):
            self.run_targeted()

        self.f.claim.assert_called_once()
        self.f.conn.commit.assert_called_once()
        self.f.finalize.assert_not_called()
        self.f.assert_no_send()

    def test_targeted_expired_delivery_never_claimed(self):
        self.fresh.return_value = False

        self.assertEqual(
            self.run_targeted(),
            {"status": "skipped", "submitted": False},
        )

        self.expire.assert_called_once()
        self.f.claim.assert_not_called()
        self.candidate.assert_not_called()
        self.f.assert_no_send()

    def test_targeted_terminal_delivery_never_retried(self):
        self.f.locked.side_effect = [
            (
                55, "accepted", 77, 42,
                "push_test", self.f.request_id,
            )
        ]

        self.assertEqual(
            self.run_targeted(),
            {"status": "not_pending", "submitted": False},
        )

        self.assert_unclaimed()

    def test_targeted_activation_withdrawn_after_claim(self):
        def withdraw():
            targeted_os.environ[
                "PSP_APNS_TEST_ENABLED"
            ] = "0"

        self.f.conn.commit.side_effect = [
            None,
            None,
        ]

        self.f.claim.side_effect = (
            lambda *args, **kwargs: withdraw()
        )

        self.assertEqual(
            self.run_targeted(),
            {"status": "uncertain", "submitted": False},
        )

        self.f.finalize.assert_called_once()
        self.assertEqual(
            self.f.finalize.call_args.args[-1],
            "AuthorizationWithdrawn",
        )

        self.f.assert_no_send()

    def test_targeted_worker_enabled_during_token_reveal(self):
        def reveal(**kwargs):
            targeted_os.environ[
                "PSP_APNS_WORKER_ENABLED"
            ] = "1"

            return self.f.raw

        self.f.provider.vault.reveal.side_effect = reveal

        self.assertEqual(
            self.run_targeted(),
            {"status": "uncertain", "submitted": False},
        )

        self.f.claim.assert_called_once()
        self.f.provider.vault.reveal.assert_called_once()
        self.f.provider.transport.submit.assert_not_called()

        self.assertEqual(
            self.f.finalize.call_args.args[-1],
            "AuthorizationWithdrawn",
        )

    def test_targeted_fresh_delivery_submits_exactly_once(self):
        self.assertEqual(
            self.run_targeted(),
            {"status": "accepted", "submitted": True},
        )

        self.assertEqual(
            self.f.locked.call_count,
            2,
        )

        self.assertEqual(
            self.cur.execute.call_count,
            2,
        )

        self.assertEqual(
            self.fresh.call_count,
            3,
        )

        self.f.claim.assert_called_once()
        self.f.finalize.assert_called_once()
        self.f.provider.vault.reveal.assert_called_once()
        self.f.provider.transport.submit.assert_called_once()

        self.assertEqual(
            self.f.conn.commit.call_count,
            2,
        )


if __name__ == "__main__":
    unittest.main()
