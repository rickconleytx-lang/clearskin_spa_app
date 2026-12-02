"""Offline Production scope verification. No real DB or Apple requests."""
import os
import unittest
from unittest.mock import MagicMock, patch

from services import psp_master_admin_apns_submission as submission
from services import psp_master_admin_apns_worker as worker
from services import psp_master_admin_apns_worker_cli as cli
from services import psp_master_admin_apns_transport as transport
from services.psp_master_admin_apns_enqueue import enqueue_new_alert_apns
import test_psp_master_admin_apns_transport_20261127 as transport_tests
import test_psp_master_admin_apns_submission_20261127 as submission_tests

LIVE = {
    "PSP_APNS_API_ENVIRONMENT": "live",
    "PSP_APNS_ENVIRONMENT": "production",
    "PSP_APNS_LIVE_ENABLED": "1",
    "PSP_APNS_TRANSPORT_ENABLED": "1",
    "PSP_APNS_WORKER_ENABLED": "1",
    "PSP_APNS_ENQUEUE_ENABLED": "1",
}
SCOPE = ("live", "production")

class ProductionScopeTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, LIVE, clear=True)
        env.start()
        self.addCleanup(env.stop)

    def test_production_enqueue_uses_live_scope(self):
        cur = MagicMock()
        cur.fetchone.side_effect = [(10,), (10, "security", None), (123,)]
        with patch("services.psp_master_admin_apns_enqueue.select_push_authorized_apns_devices", return_value=[{"device_id": 77}]) as auth:
            self.assertEqual(enqueue_new_alert_apns(cur=cur, user_id=10, alert_event_id=55), 1)
            self.assertEqual(auth.call_args.kwargs["api_environment"], "live")
            self.assertEqual(auth.call_args.kwargs["apns_environment"], "production")

    def test_production_worker_sql_uses_only_live_scope(self):
        cur = MagicMock()
        cur.fetchall.return_value = [(1,)]
        self.assertEqual(worker._recover_scoped_attempts(cur, 1, SCOPE), [1])
        sql, args = cur.execute.call_args.args
        self.assertIn("d.api_environment = %s", sql)
        self.assertIn("d.apns_environment = %s", sql)
        self.assertEqual(args, (900, *SCOPE, worker.BUNDLE_IDENTIFIER, 1))
        self.assertEqual(worker._select_pending(cur, 1, SCOPE), [1])
        sql, args = cur.execute.call_args.args
        self.assertIn("d.api_environment = %s", sql)
        self.assertIn("d.apns_environment = %s", sql)
        self.assertEqual(args, (*SCOPE, worker.BUNDLE_IDENTIFIER, False, 300, 1))

    def test_wrong_scope_or_test_event_never_authorized(self):
        cur = MagicMock()
        row = (55, "pending", 77, 42, "security", None)
        with patch.object(submission, "_lock_delivery_record", return_value=row):
            cur.fetchone.return_value = None
            self.assertIsNone(submission._locked_delivery(cur, 55, SCOPE))
            sql, args = cur.execute.call_args.args
            self.assertIn("d.api_environment = %s", sql)
            self.assertIn("d.apns_environment = %s", sql)
            self.assertIn("<> '_test'", sql)
            self.assertEqual(args, (55, 77, 42, *SCOPE, submission.BUNDLE_IDENTIFIER))
            cur.fetchone.return_value = (77,)
            self.assertEqual(submission._locked_delivery(cur, 55, SCOPE), row)

    def test_live_cli_cannot_use_local_database_factory(self):
        with patch.object(cli, "_connect") as connect:
            with self.assertRaises(cli.APNsWorkerCLIError):
                cli.load_database_factory()
            connect.assert_not_called()

    def test_master_gate_required_for_transport_and_worker(self):
        with patch.dict(os.environ, {"PSP_APNS_LIVE_ENABLED": "0"}):
            self.assertFalse(transport.apns_transport_enabled())
            self.assertFalse(worker.apns_worker_enabled())
            cur = MagicMock()
            self.assertEqual(enqueue_new_alert_apns(cur=cur, user_id=10, alert_event_id=55), 0)
            cur.execute.assert_not_called()

# Reuse the existing fully mocked transport and submission fixtures without
# collecting inherited tests again: explicitly call their setup for this case.
class ProductionTransportTests(unittest.TestCase):
    def test_production_host_and_scope_pin(self):
        fixture = transport_tests.APNsTransportTests("test_exact_sandbox_request_and_generic_payload")
        try:
            fixture.setUp()
            with patch.dict(os.environ, LIVE, clear=True):
                sender = fixture.make_sender()
                self.assertEqual(fixture.submit(sender), ("accepted", None))
                request = fixture.requests[0]
                self.assertEqual(request.url.host, "api.push.apple.com")
                self.assertEqual(request.headers["apns-topic"], transport.BUNDLE_IDENTIFIER)
            with self.assertRaises(transport.APNsTransportError):
                fixture.submit(sender)
            self.assertEqual(len(fixture.requests), 1)
        finally:
            fixture.doCleanups()

class ProductionSubmissionTests(unittest.TestCase):
    def test_live_claim_and_reveal(self):
        fixture = submission_tests.ProtectedSubmissionTests("test_submission_requires_durable_claim_and_fresh_authorization")
        try:
            fixture.setUp()
            fixture.candidate.update(api_environment="live", apns_environment="production")
            with patch.dict(os.environ, LIVE, clear=True):
                self.assertEqual(fixture.run_submission(), {"status": "accepted", "submitted": True})
            self.assertEqual(fixture.conn.commit.call_count, 2)
            self.assertEqual(fixture.authorized.call_count, 2)
            for call in fixture.authorized.call_args_list:
                self.assertEqual(call.kwargs["api_environment"], "live")
                self.assertEqual(call.kwargs["apns_environment"], "production")
            self.assertEqual(fixture.provider.vault.reveal.call_args.kwargs["api_environment"], "live")
            self.assertEqual(fixture.provider.vault.reveal.call_args.kwargs["apns_environment"], "production")
        finally:
            fixture.doCleanups()
