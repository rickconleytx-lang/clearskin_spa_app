import hashlib
import hmac
import json
import tempfile
import unittest

from pathlib import Path
from unittest.mock import MagicMock, patch
from uuid import uuid4

from services.master_admin_backup_worker import (
    BackupWorker,
    SignedTransport,
    WorkerState,
    WorkerError,
    POLL_PATH,
    RESULT_PATH,
)


class SimulatedServer:

    def __init__(self):
        self.pending = str(uuid4())
        self.active = None
        self.status = "pending"
        self.last_sequence = 0
        self.lose_result = False
        self.lose_claim = False

    def post(self, path, payload):
        sequence = payload["sequence"]

        if sequence <= self.last_sequence:
            raise WorkerError("replay")

        self.last_sequence = sequence

        if path == POLL_PATH:
            claimed = None

            if self.pending and payload["ready"]:
                self.active = self.pending
                self.pending = None
                self.status = "accepted"

                claimed = {
                    "id": self.active,
                    "status": "accepted",
                }

                if self.lose_claim:
                    self.lose_claim = False
                    raise WorkerError("simulated_connection_loss")

            return {
                "success": True,
                "request": claimed,
                "worker": {
                    "active_request_id": self.active,
                    "active_request_status": self.status,
                },
            }

        if path == RESULT_PATH:
            assert payload["request_id"] == self.active

            status = payload["status"]

            if status == "running":
                assert self.status == "accepted"
            elif status == "succeeded":
                assert self.status == "running"

            self.status = status

            identifier = self.active

            if status != "running":
                self.active = None

                if self.lose_result:
                    self.lose_result = False
                    raise WorkerError("simulated_connection_loss")

            return {
                "success": True,
                "request": {
                    "id": identifier,
                    "status": status,
                },
            }

        raise AssertionError("Unexpected endpoint")


class BackupWorkerTest(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(
            prefix="psp-backup-worker-test."
        )

        self.addCleanup(self.temp.cleanup)

        self.directory = (
            Path(self.temp.name) / "state"
        )

        self.state = WorkerState(self.directory)
        self.server = SimulatedServer()

        self.executions = 0

    def runner(self, identifier, heartbeat):
        self.executions += 1

        self.assertTrue(heartbeat())

        return {
            "status": "succeeded",
            "icloud_status": "success",
            "peachvault_status": "success",
        }

    def worker(self):
        return BackupWorker(
            WorkerState(self.directory),
            self.server,
            lambda: True,
            self.runner,
        )

    def test_signed_https_request(self):
        key = bytes.fromhex("ab" * 32)

        transport = SignedTransport(
            "https://example.invalid",
            key,
        )

        opener = MagicMock()

        opener.open.return_value.__enter__.return_value \
            .read.return_value = b'{"success":true}'

        transport.opener = opener

        with patch(
            "services.master_admin_backup_worker.time.time",
            return_value=1797200000,
        ):
            transport.post(
                POLL_PATH,
                {"sequence": 1},
            )

        sent = opener.open.call_args.args[0]

        expected = hmac.new(
            key,
            (
                f"v1\nPOST\n{POLL_PATH}\n1797200000\n"
            ).encode("ascii") + sent.data,
            hashlib.sha256,
        ).hexdigest()

        self.assertEqual(
            sent.get_method(), "POST"
        )

        self.assertEqual(
            sent.get_header(
                "X-psp-backup-signature"
            ),
            expected,
        )

        self.assertEqual(
            json.loads(sent.data),
            {"sequence": 1},
        )

        with self.assertRaises(WorkerError):
            SignedTransport(
                "http://example.invalid", key
            )

    def test_success_and_persistent_sequence(self):
        self.assertEqual(
            self.worker().run_once(),
            "succeeded",
        )

        previous_sequence = self.server.last_sequence

        self.assertEqual(self.executions, 1)
        self.assertIsNone(self.state.journal())

        self.assertEqual(
            self.worker().run_once(),
            "idle",
        )

        self.assertGreater(
            self.server.last_sequence,
            previous_sequence,
        )

        self.assertEqual(self.executions, 1)

    def test_lost_completion_response_no_rerun(self):
        self.server.lose_result = True

        with self.assertRaises(WorkerError):
            self.worker().run_once()

        self.assertEqual(self.executions, 1)

        self.assertIsNotNone(
            self.state.journal()
        )

        self.assertEqual(
            self.worker().run_once(),
            "reconciled",
        )

        self.assertEqual(self.executions, 1)
        self.assertIsNone(self.state.journal())

    def test_lost_claim_response_no_execution(self):
        self.server.lose_claim = True

        with self.assertRaises(WorkerError):
            self.worker().run_once()

        self.assertEqual(
            self.worker().run_once(),
            "unverified",
        )

        self.assertEqual(self.executions, 0)

        self.assertEqual(
            self.server.status,
            "unverified",
        )


if __name__ == "__main__":
    unittest.main()
