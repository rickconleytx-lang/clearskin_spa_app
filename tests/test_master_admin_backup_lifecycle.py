"""Integrated synthetic backup lifecycle.

Uses real PostgreSQL migrations, Flask API handlers,
worker state and manual runner. No external network.
"""

import ast
import os
import secrets
import tempfile
import time
import unittest

from functools import wraps
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import psycopg2

from flask import (
    Flask,
    flash,
    redirect,
    session,
    url_for,
)

from services.master_admin_backup_api import (
    ADMIN_PATH,
    RESULT_PATH,
    register_master_admin_backup_api,
)

from services.master_admin_backup_web import (
    register_master_admin_backup_web,
)

from services.master_admin_backup_worker import (
    BackupWorker,
    WorkerError,
    WorkerState,
)

import test_master_admin_backup_api as api_fixture
import test_master_admin_backup_runner as runner_fixture


SOCKET = os.environ.get("PSP_LIFECYCLE_TEST_SOCKET")


def connection():
    if not SOCKET:
        raise RuntimeError(
            "Disposable lifecycle database required."
        )

    return psycopg2.connect(
        host=SOCKET,
        port=55439,
        dbname="postgres",
        user="psp_lifecycle_test",
        sslmode="disable",
        connect_timeout=5,
    )


class InProcessSignedTransport:

    def __init__(self, client):
        self.client = client
        self.lose_completion = False
        self.lost_completion = False

    def post(self, path, payload):
        # Reuse the existing HMAC signing fixture.
        response = api_fixture.ManualBackupAPITest.signed_post(
            self,
            path,
            payload,
        )

        if not 200 <= response.status_code < 300:
            raise WorkerError(
                "synthetic_api_http_" + str(response.status_code)
            )

        data = response.get_json()

        if not data or data.get("success") is not True:
            raise WorkerError("synthetic_api_rejected")

        if (
            self.lose_completion
            and path == RESULT_PATH
            and payload.get("status") == "succeeded"
        ):
            # The server has committed the successful
            # execution, but the worker loses its response.
            self.lose_completion = False
            self.lost_completion = True

            raise WorkerError("simulated_completion_response_loss")

        return data


def actual_web_authentication():
    source = Path("app.py").read_text(encoding="utf-8")
    tree = ast.parse(source)

    names = (
        "login_required",
        "master_admin_required",
        "_security_form_csrf_token",
        "_security_form_csrf_valid",
    )

    functions = {
        node.name: node
        for node in tree.body
        if isinstance(node, ast.FunctionDef)
    }

    namespace = {
        "wraps": wraps,
        "session": session,
        "flash": flash,
        "redirect": redirect,
        "url_for": url_for,
        "time": time,
        "secrets": secrets,
    }

    exec(
        compile(
            ast.Module(
                body=[functions[name] for name in names],
                type_ignores=[],
            ),
            "lifecycle_web_auth",
            "exec",
        ),
        namespace,
    )

    return namespace


@unittest.skipUnless(
    SOCKET,
    "Disposable lifecycle database required.",
)
class BackupLifecycleTest(unittest.TestCase):

    def setUp(self):
        environment = patch.dict(
            os.environ,
            {
                "PSP_MANUAL_BACKUP_WORKER_ID": "test-imac",
                "PSP_MANUAL_BACKUP_HMAC_KEY":
                    api_fixture.TEST_KEY.hex(),
            },
        )

        environment.start()
        self.addCleanup(environment.stop)

        app = Flask(__name__)
        app.secret_key = "synthetic-lifecycle-test-only"
        app.config["TESTING"] = True

        register_master_admin_backup_api(
            app,
            get_connection=connection,
            require_master_admin=api_fixture.test_admin_required,
            get_admin_identity=lambda: "101",
        )

        auth = actual_web_authentication()

        register_master_admin_backup_web(
            app,
            get_connection=connection,
            login_required=auth["login_required"],
            master_admin_required=auth["master_admin_required"],
            csrf_token=auth["_security_form_csrf_token"],
            csrf_valid=auth["_security_form_csrf_valid"],
        )

        self.client = app.test_client()

        self.admin_headers = {
            "X-Test-Role": "master_admin",
        }

        self.transport = InProcessSignedTransport(
            self.client
        )

        # Reuse the actual synthetic script and real
        # ManualBackupRunner from the earlier runner tests.
        self.fixture = runner_fixture.ManualBackupRunnerTest(
            "test_execution_and_shared_lock"
        )

        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()

        self.runner = self.fixture.runner

        self.marker = self.fixture.marker

        self.original_marker = self.marker.read_bytes()
        self.original_marker_mtime = self.marker.stat().st_mtime_ns

        temporary = tempfile.TemporaryDirectory(
            prefix="psp-lifecycle-state."
        )

        self.addCleanup(temporary.cleanup)

        self.state_directory = (
            Path(temporary.name) / "state"
        )

        self.executions = []

    def execute(self, identifier, heartbeat):
        self.executions.append(identifier)

        return self.runner(
            identifier,
            heartbeat,
        )

    def worker(self):
        return BackupWorker(
            WorkerState(self.state_directory),
            self.transport,
            self.runner.ready,
            self.execute,
        )

    def submit_web(self):
        key = str(uuid4())

        with self.client.session_transaction() as data:
            data["user_id"] = 101
            data["role"] = "master_admin"

            data["_security_form_csrf"] = {
                "token": "synthetic-csrf-token",
                "user_id": 101,
                "issued_at": int(time.time()),
            }

        response = self.client.post(
            "/master-admin/system-backup",
            data={
                "csrf_token": "synthetic-csrf-token",
                "idempotency_key": key,
                "confirm_backup": "yes",
            },
        )

        self.assertEqual(response.status_code, 303)

        conn = connection()

        try:
            with conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT id::text, status, request_source
                        FROM master_admin_backup_requests
                        WHERE idempotency_key = %s
                        """,
                        (key,),
                    )

                    row = cur.fetchone()

                    self.assertIsNotNone(row)
                    self.assertEqual(row[1:], ("pending", "web"))

                    return row[0]
        finally:
            conn.close()

    def submit_swift(self, key):
        response = self.client.post(
            ADMIN_PATH,
            json={
                "idempotency_key": key,
            },
            headers=self.admin_headers,
        )

        self.assertIn(
            response.status_code,
            (200, 201, 202),
            response.get_data(as_text=True),
        )

        data = response.get_json()

        self.assertTrue(data["success"])

        return data

    def history(self):
        response = self.client.get(
            "/api/master-admin/system-backup-history",
            headers=self.admin_headers,
        )

        self.assertEqual(response.status_code, 200)

        self.assertTrue(response.get_json()["success"])

        return response.get_json()["history"]["items"]

    def verify_result(self, identifier, source):
        row = next(
            item for item in self.history()
            if item["id"] == "manual:" + identifier
        )

        self.assertEqual(row["kind"], "manual")
        self.assertEqual(row["request_source"], source)
        self.assertEqual(row["status"], "succeeded")
        self.assertEqual(row["icloud_status"], "success")
        self.assertEqual(row["peachvault_status"], "success")
        self.assertIsNotNone(row["started_at"])
        self.assertIsNotNone(row["finished_at"])

        directory = self.fixture.runs / identifier

        self.assertTrue(
            (directory / "manual_backup_status.json").is_file()
        )

        self.assertTrue(
            (directory / "last_core_backup_success").is_file()
        )

        self.assertEqual(
            self.marker.read_bytes(),
            self.original_marker,
        )

        self.assertEqual(
            self.marker.stat().st_mtime_ns,
            self.original_marker_mtime,
        )

    def test_complete_web_and_swift_lifecycle(self):
        web_id = self.submit_web()

        self.assertEqual(
            self.worker().run_once(),
            "succeeded",
        )

        self.verify_result(web_id, "web")

        self.assertEqual(self.executions, [web_id])

        self.assertEqual(
            self.worker().run_once(),
            "idle",
        )

        print(
            "\nPASS: Web request executed once "
            "and recorded both destinations."
        )

        key = str(uuid4())

        first = self.submit_swift(key)

        swift_id = first["request"]["id"]

        duplicate = self.submit_swift(key)

        self.assertEqual(
            duplicate["request"]["id"],
            swift_id,
        )

        self.assertFalse(duplicate["created"])

        print("PASS: Swift duplicate request consolidated.")

        self.transport.lose_completion = True

        with self.assertRaises(WorkerError):
            self.worker().run_once()

        self.assertTrue(
            self.transport.lost_completion
        )

        self.verify_result(swift_id, "swift")

        print(
            "PASS: Server retained successful completion "
            "despite simulated response loss."
        )

        # Recreate the coordinator and persistent state,
        # simulating a subsequent worker invocation.
        self.assertEqual(
            self.worker().run_once(),
            "reconciled",
        )

        self.assertEqual(
            self.worker().run_once(),
            "idle",
        )

        self.assertEqual(
            self.executions,
            [web_id, swift_id],
        )

        self.assertIsNone(
            WorkerState(self.state_directory).journal()
        )

        print("PASS: Lost completion reconciled without rerun.")

        items = self.history()

        self.assertEqual(len(items), 2)

        self.assertEqual(
            {item["request_source"] for item in items},
            {"web", "swift"},
        )

        self.assertTrue(self.runner.ready())

        print("PASS: Both request sources appear in combined history.")
        print("PASS: Shared execution lock released.")
        print("PASS: Nightly success marker completely unchanged.")


if __name__ == "__main__":
    unittest.main()
