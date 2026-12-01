"""Unit tests for LOCAL-ONLY simulated APNs coordinator."""

import unittest
from uuid import UUID
from unittest.mock import MagicMock, patch

from services.psp_master_admin_apns_simulated_submission import (
    APNsSimulationError,
    BUNDLE,
    simulate_apns_submission,
)

MODULE = "services.psp_master_admin_apns_simulated_submission"

PENDING = (44, "pending", 77, 10, "security", None)
ATTEMPTING = (
    44, "attempting", 77, 10, "security",
    "00000000-0000-4000-8000-000000000001",
)
CANDIDATES = [{"device_id": 77}]


def setup_db(*fetches):
    conn = MagicMock()
    conn.autocommit = False

    cur = MagicMock()
    remaining = iter(fetches)

    def fetchone():
        sql = cur.execute.call_args.args[0]

        if "SELECT user_id" in sql:
            return (10,)

        if "SELECT master_admin_user_id" in sql:
            return (10,)

        if (
            "l.master_admin_alert_event_id" in sql
            and "FOR UPDATE" not in sql
            and "UPDATE public.master_admin_apns_deliveries" not in sql
        ):
            if fetches == (None,):
                return None

            return (10, 55)

        return next(remaining)

    cur.fetchone.side_effect = fetchone

    conn.cursor.return_value.__enter__.return_value = cur

    return conn, cur


def run(conn, **kwargs):
    # Make the dynamically generated phase-1 request ID
    # match the synthetic phase-2 database row.
    #
    # This affects only tests. The real coordinator keeps
    # generating a fresh UUID for every claimed delivery.
    with patch(
        MODULE + ".uuid.uuid4",
        return_value=UUID(ATTEMPTING[5]),
    ):
        return simulate_apns_submission(
            connection_factory=lambda: conn,
            delivery_id=44,
            **kwargs,
        )


class APNsSimulatedSubmissionTests(unittest.TestCase):

    def test_invalid_delivery_id(self):
        for invalid in (None, True, 0, -1, "44", 44.0):
            with self.subTest(invalid=invalid):
                with self.assertRaises(APNsSimulationError):
                    simulate_apns_submission(
                        connection_factory=lambda: None,
                        delivery_id=invalid,
                    )

    def test_nonlocal_and_production_modes_blocked(self):
        for options in (
            {"api_environment": "live"},
            {"apns_environment": "production"},
            {"bundle_identifier": "other.app"},
        ):
            with self.subTest(options=options):
                with self.assertRaises(APNsSimulationError):
                    simulate_apns_submission(
                        connection_factory=lambda: None,
                        delivery_id=44,
                        **options,
                    )

    def test_unsupported_result_blocked(self):
        with self.assertRaises(APNsSimulationError):
            simulate_apns_submission(
                connection_factory=lambda: None,
                delivery_id=44,
                simulated_result="real_apple_request",
            )

    def test_explicit_transactions_required(self):
        conn, _ = setup_db()
        conn.autocommit = True
        with self.assertRaises(APNsSimulationError):
            run(conn)
        conn.close.assert_called_once()

    def test_missing_delivery_does_not_send(self):
        conn, _ = setup_db(None)
        with patch(MODULE + "._simulated_submit") as send:
            result = run(conn)
        self.assertEqual(result["status"], "not_found")
        self.assertFalse(result["submitted"])
        send.assert_not_called()

    def test_previously_claimed_delivery_never_retries(self):
        conn, _ = setup_db(ATTEMPTING)
        with patch(MODULE + "._simulated_submit") as send:
            result = run(conn)
        self.assertEqual(result["status"], "not_pending")
        send.assert_not_called()

    def test_missing_authorization_skips_before_claim(self):
        conn, cur = setup_db(PENDING, (44,))
        with patch(
            MODULE + ".select_push_authorized_apns_devices",
            return_value=[],
        ), patch(MODULE + "._simulated_submit") as send:
            result = run(conn)

        self.assertEqual(result["status"], "skipped")
        self.assertFalse(result["submitted"])
        self.assertEqual(conn.commit.call_count, 1)
        send.assert_not_called()

        statements = [
            call.args[0]
            for call in cur.execute.call_args_list
        ]
        self.assertTrue(
            any("status = 'skipped'" in s for s in statements)
        )

    def test_other_device_does_not_authorize_target(self):
        conn, _ = setup_db(PENDING, (44,))
        with patch(
            MODULE + ".select_push_authorized_apns_devices",
            return_value=[{"device_id": 999}],
        ), patch(MODULE + "._simulated_submit") as send:
            result = run(conn)

        self.assertEqual(result["status"], "skipped")
        send.assert_not_called()

    def test_accepted_requires_durable_claim_first(self):
        conn, cur = setup_db(
            PENDING, (44,), ATTEMPTING, (44,),
        )

        with patch(
            MODULE + ".select_push_authorized_apns_devices",
            return_value=CANDIDATES,
        ), patch(
            MODULE + "._simulated_submit"
        ) as submit:

            def check_durable(mode):
                self.assertEqual(mode, "accepted")
                self.assertEqual(conn.commit.call_count, 1)
                return ("accepted", None)

            submit.side_effect = check_durable
            result = run(conn)

        self.assertEqual(result, {
            "status": "accepted",
            "submitted": True,
        })
        self.assertEqual(conn.commit.call_count, 2)
        self.assertEqual(submit.call_count, 1)

        statements = [
            call.args[0]
            for call in cur.execute.call_args_list
        ]
        self.assertEqual(
            sum("FOR NO KEY UPDATE" in s for s in statements),
            2,
        )

        self.assertEqual(
            sum("FOR UPDATE OF l" in s for s in statements),
            2,
        )

        self.assertFalse(
            any("FOR UPDATE OF l, e" in s for s in statements)
        )

        # Verify the same explicit lock order in both phases.
        for start in (0, 5):
            self.assertIn(
                "FOR NO KEY UPDATE",
                statements[start + 1],
            )

            self.assertIn(
                "FROM public.master_admin_alert_events",
                statements[start + 2],
            )

            self.assertIn(
                "FOR UPDATE",
                statements[start + 2],
            )

            self.assertIn(
                "FOR UPDATE OF l",
                statements[start + 3],
            )
        self.assertTrue(
            any("attempt_count = 1" in s for s in statements)
        )

    def test_rejected_result(self):
        conn, _ = setup_db(
            PENDING, (44,), ATTEMPTING, (44,),
        )
        with patch(
            MODULE + ".select_push_authorized_apns_devices",
            return_value=CANDIDATES,
        ):
            result = run(conn, simulated_result="rejected")

        self.assertEqual(result["status"], "rejected")
        self.assertTrue(result["submitted"])

    def test_timeout_becomes_uncertain(self):
        conn, _ = setup_db(
            PENDING, (44,), ATTEMPTING, (44,),
        )
        with patch(
            MODULE + ".select_push_authorized_apns_devices",
            return_value=CANDIDATES,
        ):
            result = run(conn, simulated_result="timeout")

        self.assertEqual(result["status"], "uncertain")
        self.assertTrue(result["submitted"])

    def test_transport_error_becomes_uncertain(self):
        conn, _ = setup_db(
            PENDING, (44,), ATTEMPTING, (44,),
        )
        with patch(
            MODULE + ".select_push_authorized_apns_devices",
            return_value=CANDIDATES,
        ):
            result = run(conn, simulated_result="error")

        self.assertEqual(result["status"], "uncertain")
        self.assertTrue(result["submitted"])

    def test_interrupted_after_claim_never_submits(self):
        conn, _ = setup_db(PENDING, (44,))
        with patch(
            MODULE + ".select_push_authorized_apns_devices",
            return_value=CANDIDATES,
        ), patch(MODULE + "._simulated_submit") as send:
            result = run(conn, interrupt_after_claim=True)

        self.assertEqual(result["status"], "attempting")
        self.assertTrue(result["interrupted"])
        self.assertFalse(result["submitted"])
        self.assertEqual(conn.commit.call_count, 1)
        send.assert_not_called()

    def test_authorization_rechecked_after_claim(self):
        conn, _ = setup_db(
            PENDING, (44,), ATTEMPTING, (44,),
        )
        with patch(
            MODULE + ".select_push_authorized_apns_devices",
            side_effect=[CANDIDATES, []],
        ) as authorization, patch(
            MODULE + "._simulated_submit"
        ) as send:
            result = run(conn)

        self.assertEqual(authorization.call_count, 2)
        self.assertEqual(result["status"], "uncertain")
        self.assertFalse(result["submitted"])
        send.assert_not_called()

    def test_claim_identity_change_blocks_submission(self):
        changed = (
            44, "attempting", 999, 10, "security",
            ATTEMPTING[5],
        )
        conn, _ = setup_db(PENDING, (44,), changed)

        with patch(
            MODULE + ".select_push_authorized_apns_devices",
            return_value=CANDIDATES,
        ), patch(MODULE + "._simulated_submit") as send:
            with self.assertRaises(APNsSimulationError):
                run(conn)

        send.assert_not_called()
        conn.rollback.assert_called()
        self.assertEqual(conn.commit.call_count, 1)

    def test_request_id_mismatch_blocks_simulation(self):
        mismatched = (
            44, "attempting", 77, 10, "security",
            "00000000-0000-4000-8000-000000000002",
        )

        conn, _ = setup_db(
            PENDING, (44,), mismatched
        )

        with patch(
            MODULE + ".select_push_authorized_apns_devices",
            return_value=CANDIDATES,
        ), patch(
            MODULE + "._simulated_submit"
        ) as submit:
            with self.assertRaisesRegex(
                APNsSimulationError,
                "Claim changed",
            ):
                run(conn)

        submit.assert_not_called()
        self.assertEqual(conn.commit.call_count, 1)
        conn.rollback.assert_called()

    def test_authorization_error_after_claim_does_not_retry(self):
        conn, _ = setup_db(
            PENDING, (44,), ATTEMPTING,
        )
        with patch(
            MODULE + ".select_push_authorized_apns_devices",
            side_effect=[
                CANDIDATES,
                RuntimeError("synthetic database error"),
            ],
        ), patch(MODULE + "._simulated_submit") as send:
            with self.assertRaises(RuntimeError):
                run(conn)

        self.assertEqual(conn.commit.call_count, 1)
        conn.rollback.assert_called()
        send.assert_not_called()

    def test_claim_commit_failure_prevents_simulation(self):
        conn, _ = setup_db(PENDING, (44,))
        conn.commit.side_effect = RuntimeError(
            "synthetic commit failure"
        )

        with patch(
            MODULE + ".select_push_authorized_apns_devices",
            return_value=CANDIDATES,
        ), patch(MODULE + "._simulated_submit") as send:
            with self.assertRaises(RuntimeError):
                run(conn)

        send.assert_not_called()
        conn.rollback.assert_called()

    def test_finalization_failure_does_not_retry(self):
        conn, _ = setup_db(
            PENDING, (44,), ATTEMPTING, None,
        )

        with patch(
            MODULE + ".select_push_authorized_apns_devices",
            return_value=CANDIDATES,
        ):
            with self.assertRaises(APNsSimulationError):
                run(conn)

        self.assertEqual(conn.commit.call_count, 1)
        conn.rollback.assert_called()

    def test_source_has_no_network_or_apple_client(self):
        from pathlib import Path
        source = (
            Path(__file__).resolve().parents[1]
            / "services/psp_master_admin_apns_simulated_submission.py"
        ).read_text()

        for forbidden in (
            "import requests",
            "import httpx",
            "import socket",
            "urllib.request",
            "api.push.apple.com",
            "device_token_ciphertext",
            "vault.reveal(",
        ):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, source)


    def test_missing_account_prevents_delivery_claim(self):
        conn, cur = setup_db(PENDING)

        cur.fetchone.side_effect = [
            (10, 55),
            None,
        ]

        with patch(
            MODULE + ".select_push_authorized_apns_devices"
        ) as authorization, patch(
            MODULE + "._simulated_submit"
        ) as submit:

            result = run(conn)

        self.assertEqual(result["status"], "not_found")
        self.assertFalse(result["submitted"])
        self.assertEqual(cur.execute.call_count, 2)

        authorization.assert_not_called()
        submit.assert_not_called()
        conn.commit.assert_not_called()
        conn.rollback.assert_called()

    def test_changed_event_owner_prevents_delivery_claim(self):
        conn, cur = setup_db(PENDING)

        cur.fetchone.side_effect = [
            (10, 55),
            (10,),
            (99,),
        ]

        with patch(
            MODULE + ".select_push_authorized_apns_devices"
        ) as authorization, patch(
            MODULE + "._simulated_submit"
        ) as submit:

            with self.assertRaisesRegex(
                APNsSimulationError,
                "ownership changed",
            ):
                run(conn)

        self.assertEqual(cur.execute.call_count, 3)

        authorization.assert_not_called()
        submit.assert_not_called()
        conn.commit.assert_not_called()
        conn.rollback.assert_called()


if __name__ == "__main__":
    unittest.main()
