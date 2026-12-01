"""Regression tests for permanent push opt-out cancellation."""

import unittest
import uuid

from unittest.mock import MagicMock, patch

from services import (
    psp_master_admin_apns_preferences as preferences,
)

from services import (
    psp_master_admin_apns_simulated_submission as coordinator,
)


class APNsOptOutTests(unittest.TestCase):

    def setUp(self):
        self.cur = MagicMock()
        self.audit = MagicMock()

        verifier = patch.object(
            preferences,
            "check_password_hash",
            return_value=True,
        )

        verifier.start()
        self.addCleanup(verifier.stop)

    def prepare(self, enabled):
        self.cur.fetchone.side_effect = [
            ("synthetic-hash",),
            (100, not enabled, True, True, True, True),
            (100, enabled, True, True, True, True),
        ]

    def update(self, enabled):
        return preferences.set_push_preference(
            cur=self.cur,
            user_id=42,
            enabled=enabled,
            current_password="synthetic-password",
            audit=self.audit,
        )

    def cancellation_statements(self):
        return [
            call
            for call in self.cur.execute.call_args_list
            if "UPDATE public.master_admin_apns_deliveries"
                in call.args[0]
        ]

    def test_opt_out_finalizes_only_owned_nonterminal_deliveries(self):
        self.prepare(False)

        result = self.update(False)

        self.assertEqual(result["status"], "success")
        self.assertTrue(result["changed"])

        statements = self.cancellation_statements()

        self.assertEqual(len(statements), 1)

        sql, params = statements[0].args
        compact = " ".join(sql.split())

        self.assertEqual(params, (42,))

        self.assertIn(
            "device.master_admin_user_id = %s",
            compact,
        )

        self.assertIn(
            "d.status IN ('pending', 'attempting')",
            compact,
        )

        self.assertIn(
            "WHEN d.status = 'pending' THEN 'skipped'",
            compact,
        )

        self.assertIn("ELSE 'uncertain'", compact)

        self.assertIn(
            "provider_reason = 'PushPreferenceDisabled'",
            compact,
        )

        self.assertNotIn("attempt_count =", compact)
        self.assertNotIn("request_apns_id =", compact)
        self.assertNotIn("attempted_at =", compact)

        self.audit.assert_called_once()

        self.cur.connection.commit.assert_not_called()

    def device_revocation_statements(self):
        return [
            call
            for call in self.cur.execute.call_args_list
            if "UPDATE public.master_admin_apns_devices"
                in call.args[0]
        ]

    def test_opt_out_revokes_all_owned_devices(self):
        self.prepare(False)

        result = self.update(False)

        self.assertEqual(result["status"], "success")
        self.assertTrue(result["changed"])

        statements = self.device_revocation_statements()
        self.assertEqual(len(statements), 1)

        sql, params = statements[0].args
        compact = " ".join(sql.split())

        self.assertEqual(params, (42,))
        self.assertIn("push_enabled = FALSE", compact)
        self.assertIn("revoked_at = NOW()", compact)
        self.assertIn(
            "revoked_reason = 'account_push_disabled'",
            compact,
        )
        self.assertIn(
            "WHERE master_admin_user_id = %s",
            compact,
        )
        self.assertIn("AND revoked_at IS NULL", compact)
        self.assertNotIn("DELETE", compact.upper())

        self.audit.assert_called_once()
        self.cur.connection.commit.assert_not_called()

    def test_opt_in_does_not_reactivate_devices(self):
        self.prepare(True)

        result = self.update(True)

        self.assertEqual(result["status"], "success")
        self.assertEqual(
            self.device_revocation_statements(), []
        )

    def test_revocation_failure_propagates_before_audit(self):
        self.prepare(False)

        self.cur.execute.side_effect = [
            None,
            None,
            None,
            None,
            RuntimeError("Synthetic revocation failure"),
        ]

        with self.assertRaisesRegex(
            RuntimeError,
            "revocation failure",
        ):
            self.update(False)

        self.audit.assert_not_called()
        self.cur.connection.commit.assert_not_called()

    def test_opt_in_never_reopens_deliveries(self):
        self.prepare(True)

        result = self.update(True)

        self.assertEqual(result["status"], "success")

        self.assertEqual(
            self.cancellation_statements(),
            [],
        )

        self.audit.assert_called_once()

    def test_cancellation_failure_propagates_before_audit(self):
        self.prepare(False)

        self.cur.execute.side_effect = [
            None,
            None,
            None,
            RuntimeError("Synthetic cancellation failure"),
        ]

        with self.assertRaisesRegex(
            RuntimeError,
            "cancellation failure",
        ):
            self.update(False)

        self.audit.assert_not_called()
        self.cur.connection.commit.assert_not_called()


class APNsWithdrawnClaimTests(unittest.TestCase):

    def simulate(self, mismatched=False):
        conn = MagicMock()
        conn.autocommit = False

        request_id = uuid.uuid4()

        pending = (
            55, "pending", 77, 42, "security", None
        )

        finalized = (
            55,
            "uncertain",
            77,
            42,
            "security",
            uuid.uuid4() if mismatched else request_id,
        )

        with patch.object(
            coordinator,
            "_locked_delivery",
            side_effect=[pending, finalized],
        ), patch.object(
            coordinator,
            "_authorized",
            return_value=True,
        ) as authorize, patch.object(
            coordinator,
            "_update_one",
        ) as update, patch.object(
            coordinator,
            "_simulated_submit",
        ) as submit, patch.object(
            coordinator.uuid,
            "uuid4",
            return_value=request_id,
        ):

            if mismatched:
                with self.assertRaises(
                    coordinator.APNsSimulationError
                ):
                    coordinator.simulate_apns_submission(
                        connection_factory=lambda: conn,
                        delivery_id=55,
                    )

            else:
                result = coordinator.simulate_apns_submission(
                    connection_factory=lambda: conn,
                    delivery_id=55,
                )

                self.assertEqual(result, {
                    "status": "uncertain",
                    "submitted": False,
                })

            submit.assert_not_called()

            # Only the original durable attempt claim was written.
            update.assert_called_once()
            authorize.assert_called_once()

            conn.commit.assert_called_once()
            conn.rollback.assert_called_once()
            conn.close.assert_called_once()

    def test_finalized_claim_prevents_submission(self):
        self.simulate()

    def test_mismatched_claim_still_fails_closed(self):
        self.simulate(mismatched=True)


if __name__ == "__main__":
    unittest.main()
