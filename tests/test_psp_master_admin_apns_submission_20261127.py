"""Offline protected APNs coordinator regression tests."""

import unittest
import os
import uuid

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from services import (
    psp_master_admin_apns_submission as submission,
)


class ProtectedSubmissionTests(unittest.TestCase):

    def setUp(self):
        environment = patch.dict(os.environ, {
            "PSP_APNS_API_ENVIRONMENT": "local",
            "PSP_APNS_ENVIRONMENT": "development",
        }, clear=True)
        environment.start()
        self.addCleanup(environment.stop)
        self.conn = MagicMock()
        self.conn.autocommit = False

        self.factory = MagicMock(
            return_value=self.conn
        )

        self.provider = SimpleNamespace(
            vault=MagicMock(),
            transport=MagicMock(),
        )

        self.raw = bytes(range(32))

        self.provider.vault.reveal.return_value = self.raw

        self.provider.transport.submit.return_value = (
            "accepted", None
        )

        self.request_id = uuid.uuid4()

        self.pending = (
            55, "pending", 77, 42, "security", None
        )

        self.claimed = (
            55, "attempting", 77, 42,
            "security", self.request_id,
        )

        self.candidate = {
            "device_id": 77,
            "installation_id": str(uuid.uuid4()),
            "device_token_hmac": "synthetic-hmac",
            "device_token_ciphertext": "synthetic-ciphertext",
            "api_environment": "local",
            "apns_environment": "development",
            "bundle_identifier": submission.BUNDLE_IDENTIFIER,
        }

        self.enabled = self.start_patch(
            "apns_transport_enabled",
            return_value=True,
        )

        self.locked = self.start_patch(
            "_locked_delivery",
            side_effect=[self.pending, self.claimed],
        )

        self.authorized = self.start_patch(
            "select_push_authorized_apns_devices",
            return_value=[self.candidate],
        )

        self.claim = self.start_patch("_claim")
        self.skip = self.start_patch("_skip")
        self.finalize = self.start_patch("_finalize")

        identifier = patch.object(
            submission.uuid,
            "uuid4",
            return_value=self.request_id,
        )

        identifier.start()
        self.addCleanup(identifier.stop)

    def start_patch(self, name, **kwargs):
        patcher = patch.object(
            submission, name, **kwargs
        )

        result = patcher.start()
        self.addCleanup(patcher.stop)

        return result

    def run_submission(self):
        return submission.submit_apns_delivery(
            connection_factory=self.factory,
            provider=self.provider,
            delivery_id=55,
        )

    def assert_no_send(self):
        self.provider.vault.reveal.assert_not_called()
        self.provider.transport.submit.assert_not_called()

    def test_disabled_transport_never_opens_database(self):
        self.enabled.return_value = False

        self.assertEqual(
            self.run_submission(),
            {"status": "disabled", "submitted": False},
        )

        self.factory.assert_not_called()
        self.assert_no_send()

    def test_missing_delivery_never_claimed(self):
        self.locked.side_effect = [None]

        self.assertEqual(
            self.run_submission(),
            {"status": "not_found", "submitted": False},
        )

        self.claim.assert_not_called()
        self.assert_no_send()

    def test_nonpending_delivery_never_retried(self):
        self.locked.side_effect = [self.claimed]

        self.assertEqual(
            self.run_submission(),
            {"status": "not_pending", "submitted": False},
        )

        self.claim.assert_not_called()
        self.assert_no_send()

    def test_authorization_denied_before_claim(self):
        self.authorized.return_value = []

        self.assertEqual(
            self.run_submission(),
            {"status": "skipped", "submitted": False},
        )

        self.skip.assert_called_once()
        self.claim.assert_not_called()
        self.assert_no_send()

    def test_submission_requires_durable_claim_and_fresh_authorization(self):
        def send(**kwargs):
            self.conn.commit.assert_called_once()
            self.claim.assert_called_once()

            self.assertEqual(
                self.authorized.call_count, 2
            )

            self.assertEqual(
                kwargs,
                {
                    "device_token": self.raw,
                    "request_id": str(self.request_id),
                },
            )

            self.finalize.assert_not_called()

            return "accepted", None

        self.provider.transport.submit.side_effect = send

        self.assertEqual(
            self.run_submission(),
            {"status": "accepted", "submitted": True},
        )

        self.provider.vault.reveal.assert_called_once()
        self.finalize.assert_called_once()

        self.assertEqual(
            self.finalize.call_args.args[-2:],
            ("accepted", None),
        )

        self.assertEqual(self.conn.commit.call_count, 2)
        self.conn.close.assert_called_once()

    def test_authorization_withdrawn_after_claim(self):
        self.authorized.side_effect = [
            [self.candidate], []
        ]

        self.assertEqual(
            self.run_submission(),
            {"status": "uncertain", "submitted": False},
        )

        self.assert_no_send()

        self.assertEqual(
            self.finalize.call_args.args[-2:],
            ("uncertain", "AuthorizationWithdrawn"),
        )

    def test_transport_disabled_after_claim(self):
        self.enabled.side_effect = [True, False]

        self.assertEqual(
            self.run_submission(),
            {"status": "uncertain", "submitted": False},
        )

        self.assert_no_send()

        self.assertEqual(
            self.finalize.call_args.args[-2:],
            ("uncertain", "TransportDisabled"),
        )

    def test_canceled_claim_never_submitted(self):
        finalized = (
            55, "uncertain", 77, 42,
            "security", self.request_id,
        )

        self.locked.side_effect = [
            self.pending, finalized
        ]

        self.assertEqual(
            self.run_submission(),
            {"status": "uncertain", "submitted": False},
        )

        self.assert_no_send()
        self.finalize.assert_not_called()

    def test_changed_claim_fails_closed(self):
        changed = (
            55, "attempting", 77, 42,
            "security", uuid.UUID(
                "12345678-1234-4234-8234-123456789abc"
            ),
        )

        self.locked.side_effect = [
            self.pending, changed
        ]

        with self.assertRaises(
            submission.APNsSubmissionError
        ):
            self.run_submission()

        self.assert_no_send()
        self.conn.rollback.assert_called_once()

    def test_token_verification_failure_blocks_provider(self):
        self.provider.vault.reveal.side_effect = (
            RuntimeError("synthetic-private-data")
        )

        self.assertEqual(
            self.run_submission(),
            {"status": "uncertain", "submitted": False},
        )

        self.provider.transport.submit.assert_not_called()

        self.assertEqual(
            self.finalize.call_args.args[-2:],
            ("uncertain", "TokenVerificationFailed"),
        )

    def test_provider_rejection_finalized(self):
        self.provider.transport.submit.return_value = (
            "rejected", "BadDeviceToken"
        )

        self.assertEqual(
            self.run_submission(),
            {"status": "rejected", "submitted": True},
        )

        self.assertEqual(
            self.finalize.call_args.args[-2:],
            ("rejected", "BadDeviceToken"),
        )

        self.provider.transport.submit.assert_called_once()

    def test_untrusted_provider_reason_not_persisted(self):
        self.provider.transport.submit.return_value = (
            "rejected", "synthetic-private-provider-data"
        )

        self.assertEqual(
            self.run_submission(),
            {"status": "uncertain", "submitted": True},
        )

        self.assertEqual(
            self.finalize.call_args.args[-2:],
            ("uncertain", "InvalidProviderOutcome"),
        )

    def test_provider_exception_never_retries(self):
        self.provider.transport.submit.side_effect = (
            RuntimeError("synthetic-private-data")
        )

        self.assertEqual(
            self.run_submission(),
            {"status": "uncertain", "submitted": True},
        )

        self.provider.transport.submit.assert_called_once()

        self.assertEqual(
            self.finalize.call_args.args[-2:],
            ("uncertain", "ProviderTransportError"),
        )

    def test_claim_commit_failure_prevents_submission(self):
        self.conn.commit.side_effect = (
            RuntimeError("synthetic-commit-failure")
        )

        with self.assertRaises(
            submission.APNsSubmissionError
        ):
            self.run_submission()

        self.assert_no_send()
        self.finalize.assert_not_called()
        self.conn.rollback.assert_called_once()

    def test_finalization_failure_does_not_retry(self):
        self.finalize.side_effect = (
            RuntimeError("synthetic-finalization-failure")
        )

        with self.assertRaisesRegex(
            submission.APNsSubmissionError,
            "^Protected APNs submission failed$",
        ):
            self.run_submission()

        self.provider.transport.submit.assert_called_once()
        self.conn.commit.assert_called_once()
        self.conn.rollback.assert_called_once()

    def test_wrong_device_context_blocks_claim(self):
        self.candidate["apns_environment"] = "production"

        with self.assertRaises(
            submission.APNsSubmissionError
        ):
            self.run_submission()

        self.claim.assert_not_called()
        self.assert_no_send()


    def test_inactive_token_revokes_only_after_finalization(self):
        self.provider.transport.submit.return_value = (
            "rejected", "Unregistered"
        )

        def revoke(cur, row, scope):
            self.assertEqual(scope, ("local", "development"))
            self.finalize.assert_called_once()

            self.assertEqual(
                self.finalize.call_args.args[-2:],
                ("rejected", "Unregistered"),
            )

            self.conn.commit.assert_called_once()
            self.assertEqual(row, self.claimed)

        with patch.object(
            submission,
            "_revoke_inactive_device",
            side_effect=revoke,
        ) as revocation:

            self.assertEqual(
                self.run_submission(),
                {"status": "rejected", "submitted": True},
            )

            revocation.assert_called_once()

        self.assertEqual(self.conn.commit.call_count, 2)

    def test_expired_token_also_revokes_registration(self):
        self.provider.transport.submit.return_value = (
            "rejected", "ExpiredToken"
        )

        with patch.object(
            submission,
            "_revoke_inactive_device",
        ) as revoke:

            self.assertEqual(
                self.run_submission(),
                {"status": "rejected", "submitted": True},
            )

            revoke.assert_called_once()

    def test_uncertain_inactive_reason_never_revokes(self):
        self.provider.transport.submit.return_value = (
            "uncertain", "Unregistered"
        )

        with patch.object(
            submission,
            "_revoke_inactive_device",
        ) as revoke:

            self.assertEqual(
                self.run_submission(),
                {"status": "uncertain", "submitted": True},
            )

            revoke.assert_not_called()

    def test_authentication_rejection_preserves_registration(self):
        self.provider.transport.submit.return_value = (
            "rejected", "InvalidProviderToken"
        )

        with patch.object(
            submission,
            "_revoke_inactive_device",
        ) as revoke:

            self.assertEqual(
                self.run_submission(),
                {"status": "rejected", "submitted": True},
            )

            revoke.assert_not_called()

    def test_revocation_failure_preserves_durable_claim(self):
        self.provider.transport.submit.return_value = (
            "rejected", "Unregistered"
        )

        with patch.object(
            submission,
            "_revoke_inactive_device",
            side_effect=RuntimeError(
                "synthetic-revocation-error"
            ),
        ):
            with self.assertRaises(
                submission.APNsSubmissionError
            ):
                self.run_submission()

        self.provider.transport.submit.assert_called_once()
        self.conn.commit.assert_called_once()
        self.conn.rollback.assert_called_once()

    def test_revocation_sql_scoped_to_exact_registration(self):
        cur = MagicMock()
        cur.fetchone.return_value = (77,)

        submission._revoke_inactive_device(
            cur,
            self.claimed,
            ("local", "development"),
        )

        self.assertEqual(cur.execute.call_count, 2)

        first, second = cur.execute.call_args_list

        sql, params = first.args
        compact = " ".join(sql.split())

        self.assertEqual(
            params,
            (77, 42, "local", "development", submission.BUNDLE_IDENTIFIER),
        )

        self.assertIn(
            "master_admin_apns_device_id = %s",
            compact,
        )

        self.assertIn(
            "master_admin_user_id = %s",
            compact,
        )

        self.assertIn("revoked_at IS NULL", compact)
        self.assertIn("push_enabled = FALSE", compact)

        sql, params = second.args
        compact = " ".join(sql.split())

        self.assertEqual(params, (77,))

        self.assertIn(
            "master_admin_apns_device_id = %s",
            compact,
        )

        self.assertIn(
            "status IN ('pending', 'attempting')",
            compact,
        )

        self.assertIn(
            "WHEN status = 'pending' THEN 'skipped'",
            compact,
        )

        self.assertIn("ELSE 'uncertain'", compact)

        for field in (
            "attempt_count =",
            "request_apns_id =",
            "attempted_at =",
        ):
            self.assertNotIn(field, compact)

        cur.connection.commit.assert_not_called()

    def test_unconfirmed_revocation_blocks_cancellation(self):
        cur = MagicMock()
        cur.fetchone.return_value = None

        with self.assertRaises(
            submission.APNsSubmissionError
        ):
            submission._revoke_inactive_device(
                cur,
                self.claimed,
                ("local", "development"),
            )

        self.assertEqual(cur.execute.call_count, 1)


if __name__ == "__main__":
    unittest.main()
