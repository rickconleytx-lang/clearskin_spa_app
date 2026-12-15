import hashlib
import hmac
import json
import os
import time
import unittest

from functools import wraps
from uuid import uuid4
from unittest.mock import patch

import psycopg2

from flask import Flask, request, jsonify

from services.master_admin_backup_api import (
    ADMIN_PATH,
    POLL_PATH,
    RESULT_PATH,
    register_master_admin_backup_api,
)


# Synthetic credentials exclusively for disposable tests.
TEST_KEY = bytes.fromhex("ab" * 32)


def connection():
    socket = os.environ["PSP_BACKUP_TEST_SOCKET"]

    if not socket.startswith("/tmp/psp-backup-api."):
        raise RuntimeError("Disposable test socket required")

    return psycopg2.connect(
        host=socket,
        port=55439,
        dbname="postgres",
        user="psp_backup_test",
    )


def test_admin_required(view):

    @wraps(view)
    def wrapped(*args, **kwargs):
        role = request.headers.get("X-Test-Role")

        if role is None:
            return jsonify(success=False), 401

        if role != "master_admin":
            return jsonify(success=False), 403

        return view(*args, **kwargs)

    return wrapped


@unittest.skipUnless(
    os.environ.get("PSP_BACKUP_TEST_SOCKET"),
    "Disposable PostgreSQL required",
)
class ManualBackupAPITest(unittest.TestCase):

    def setUp(self):
        self.environment = patch.dict(
            os.environ,
            {
                "PSP_MANUAL_BACKUP_WORKER_ID": "test-imac",
                "PSP_MANUAL_BACKUP_HMAC_KEY": TEST_KEY.hex(),
            },
        )

        self.environment.start()
        self.addCleanup(self.environment.stop)

        conn = connection()

        try:
            with conn:
                with conn.cursor() as cur:
                    cur.execute("""
                        TRUNCATE
                            master_admin_backup_worker_status,
                            master_admin_backup_requests
                    """)
        finally:
            conn.close()

        app = Flask(__name__)
        app.config["TESTING"] = True

        register_master_admin_backup_api(
            app,
            get_connection=connection,
            require_master_admin=test_admin_required,
            get_admin_identity=lambda: "test-master-admin",
        )

        self.client = app.test_client()

        self.admin_headers = {
            "X-Test-Role": "master_admin"
        }

    def signed_post(
        self,
        path,
        payload,
        *,
        timestamp=None,
        key=TEST_KEY,
        signed_path=None,
    ):
        raw = json.dumps(
            payload, separators=(",", ":")
        ).encode("utf-8")

        timestamp = str(
            int(time.time())
            if timestamp is None
            else timestamp
        )

        message = (
            f"v1\nPOST\n{signed_path or path}\n"
            f"{timestamp}\n"
        ).encode("ascii") + raw

        signature = hmac.new(
            key, message, hashlib.sha256
        ).hexdigest()

        return self.client.post(
            path,
            data=raw,
            content_type="application/json",
            headers={
                "X-PSP-Backup-Timestamp": timestamp,
                "X-PSP-Backup-Signature": signature,
            },
        )

    def poll(self, sequence, ready=True, **kwargs):
        return self.signed_post(
            POLL_PATH,
            {
                "worker_version": "test-v1",
                "sequence": sequence,
                "ready": ready,
            },
            **kwargs,
        )

    def result(self, sequence, request_id, status, **kwargs):
        return self.signed_post(
            RESULT_PATH,
            {
                "worker_version": "test-v1",
                "sequence": sequence,
                "request_id": request_id,
                "status": status,
                **kwargs,
            },
        )

    def submit(self, key=None):
        return self.client.post(
            ADMIN_PATH,
            json={
                "idempotency_key": str(key or uuid4())
            },
            headers=self.admin_headers,
        )

    def test_administrator_boundary(self):
        payload = {
            "idempotency_key": str(uuid4())
        }

        self.assertEqual(
            self.client.post(
                ADMIN_PATH, json=payload
            ).status_code,
            401,
        )

        self.assertEqual(
            self.client.post(
                ADMIN_PATH,
                json=payload,
                headers={"X-Test-Role": "business_owner"},
            ).status_code,
            403,
        )

        self.assertEqual(
            self.client.post(
                ADMIN_PATH,
                json={
                    **payload,
                    "script_path": "not-permitted",
                },
                headers=self.admin_headers,
            ).status_code,
            400,
        )

        response = self.submit()

        self.assertEqual(response.status_code, 202)

        self.assertEqual(
            response.headers["Cache-Control"],
            "no-store",
        )

    def test_worker_authentication(self):
        self.assertEqual(
            self.poll(1, key=b"incorrect-key").status_code,
            401,
        )

        self.assertEqual(
            self.poll(
                1,
                timestamp=int(time.time()) - 120,
            ).status_code,
            401,
        )

        self.assertEqual(
            self.poll(
                1, signed_path=RESULT_PATH
            ).status_code,
            401,
        )

        self.assertEqual(self.poll(1).status_code, 200)

        replay = self.poll(1)

        self.assertEqual(replay.status_code, 409)

        self.assertEqual(
            replay.get_json()["error"],
            "worker_message_replayed",
        )

        with patch.dict(
            os.environ,
            {"PSP_MANUAL_BACKUP_HMAC_KEY": ""},
        ):
            self.assertEqual(
                self.poll(2).status_code, 503
            )

    def test_complete_backup_lifecycle(self):
        key = uuid4()

        created = self.submit(key)

        self.assertEqual(created.status_code, 202)

        request_id = created.get_json()["request"]["id"]

        repeated = self.submit(key)

        self.assertEqual(repeated.status_code, 200)

        self.assertEqual(
            repeated.get_json()["request"]["id"],
            request_id,
        )

        self.assertEqual(
            self.submit().status_code, 409
        )

        accepted = self.poll(1)

        self.assertEqual(accepted.status_code, 200)

        self.assertEqual(
            accepted.get_json()["request"]["status"],
            "accepted",
        )

        heartbeat = self.poll(2)

        self.assertIsNone(
            heartbeat.get_json()["request"]
        )

        self.assertEqual(
            heartbeat.get_json()["worker"][
                "active_request_id"
            ],
            request_id,
        )

        running = self.result(
            3, request_id, "running"
        )

        self.assertEqual(running.status_code, 200)

        rejected = self.result(
            4,
            request_id,
            "succeeded",
            icloud_status="success",
            peachvault_status="failed",
        )

        self.assertEqual(rejected.status_code, 400)

        completed = self.result(
            4,
            request_id,
            "succeeded",
            icloud_status="success",
            peachvault_status="success",
        )

        self.assertEqual(completed.status_code, 200)

        overview = self.client.get(
            ADMIN_PATH,
            headers=self.admin_headers,
        ).get_json()

        self.assertTrue(overview["worker"]["online"])

        self.assertIsNone(
            overview["worker"]["active_request_id"]
        )

        self.assertEqual(
            overview["requests"][0]["status"],
            "succeeded",
        )


if __name__ == "__main__":
    unittest.main()
