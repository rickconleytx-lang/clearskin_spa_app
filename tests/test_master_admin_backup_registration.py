"""Focused tests of the actual PSP registration source.

Session database validation is simulated. The production application
is not imported, and no real database is opened.
"""

import ast
import os
import unittest

from functools import wraps
from pathlib import Path
from unittest.mock import MagicMock, patch
from uuid import uuid4

from flask import Flask, g, jsonify, request

from services.master_admin_backup_api import (
    ADMIN_PATH,
    POLL_PATH,
    RESULT_PATH,
    register_master_admin_backup_api,
)


class BackupRegistrationTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        path = (
            Path(__file__).resolve().parents[1] / "app.py"
        )

        cls.tree = ast.parse(
            path.read_text(encoding="utf-8")
        )

        cls.functions = {
            node.name: node
            for node in cls.tree.body
            if isinstance(node, ast.FunctionDef)
        }

    def test_registration_and_authorization(self):
        app = Flask(__name__)
        app.config["TESTING"] = True

        connection = MagicMock()

        def bearer_token():
            return request.headers.get("Authorization")

        def session_context(token):
            if token == "Bearer test-admin":
                return {
                    "status": "success",
                    "role": "master_admin",
                    "master_admin_user_id": 42,
                }

            if token == "Bearer test-business":
                return {
                    "status": "success",
                    "role": "business_owner",
                    "master_admin_user_id": 43,
                }

            if token == "Bearer test-missing-id":
                return {
                    "status": "success",
                    "role": "master_admin",
                }

            return {"status": "invalid"}

        namespace = {
            "app": app,
            "g": g,
            "request": request,
            "wraps": wraps,
            "jsonify": jsonify,
            "_mfa_no_store": lambda response: response,
            "_master_admin_api_bearer_token": bearer_token,
            "_master_admin_api_session_context":
                session_context,
            "get_db_connection": connection,
            "register_master_admin_backup_api":
                register_master_admin_backup_api,
        }

        registrations = [
            node for node in self.tree.body
            if isinstance(node, ast.Expr)
            and isinstance(node.value, ast.Call)
            and isinstance(node.value.func, ast.Name)
            and node.value.func.id
                == "register_master_admin_backup_api"
        ]

        self.assertEqual(len(registrations), 1)

        module = ast.Module(
            body=[
                self.functions["master_admin_api_required"],
                self.functions[
                    "_master_admin_manual_backup_identity"
                ],
                registrations[0],
            ],
            type_ignores=[],
        )

        exec(
            compile(module, "app_registration_test", "exec"),
            namespace,
        )

        client = app.test_client()

        payload = {
            "idempotency_key": str(uuid4())
        }

        self.assertEqual(
            client.post(
                ADMIN_PATH, json=payload
            ).status_code,
            401,
        )

        self.assertEqual(
            client.post(
                ADMIN_PATH,
                json=payload,
                headers={
                    "Authorization": "Bearer invalid"
                },
            ).status_code,
            401,
        )

        self.assertEqual(
            client.post(
                ADMIN_PATH,
                json=payload,
                headers={
                    "Authorization": "Bearer test-business"
                },
            ).status_code,
            403,
        )

        self.assertEqual(
            client.post(
                ADMIN_PATH,
                json=payload,
                headers={
                    "Authorization": "Bearer test-missing-id"
                },
            ).status_code,
            403,
        )

        connection.assert_not_called()

        with patch(
            "services.master_admin_backup_api."
            "create_backup_request"
        ) as create:
            create.return_value = (
                {
                    "id": str(uuid4()),
                    "status": "pending",
                    "request_source": "swift",
                },
                True,
            )

            response = client.post(
                ADMIN_PATH,
                json=payload,
                headers={
                    "Authorization": "Bearer test-admin"
                },
            )

            self.assertEqual(response.status_code, 202)

            self.assertEqual(
                create.call_args.kwargs["requested_by"],
                "42",
            )

            self.assertEqual(
                create.call_args.kwargs["request_source"],
                "swift",
            )

        with patch.dict(
            os.environ,
            {
                "PSP_MANUAL_BACKUP_WORKER_ID": "",
                "PSP_MANUAL_BACKUP_HMAC_KEY": "",
            },
        ):
            for endpoint in (POLL_PATH, RESULT_PATH):
                self.assertEqual(
                    client.post(
                        endpoint, json={"sequence": 1}
                    ).status_code,
                    503,
                )

        # Verify the exact tenant bypass branch from app.py.
        # No unrelated tenant/session hooks are executed.

        expected = ast.parse(
            'request.path.startswith("/api/master-admin/")'
            ' or request.path in {'
            '"/api/backup-worker/poll",'
            '"/api/backup-worker/result"}',
            mode="eval",
        ).body

        guards = [
            node for node in self.functions["load_spa"].body
            if isinstance(node, ast.If)
            and ast.dump(node.test) == ast.dump(expected)
        ]

        self.assertEqual(len(guards), 1)

        probe = ast.parse(
            "def tenant_bypass_probe():\n"
            "    return False\n"
        )

        probe.body[0].body.insert(0, guards[0])

        exec(
            compile(
                ast.fix_missing_locations(probe),
                "tenant_bypass_test",
                "exec",
            ),
            namespace,
        )

        check = namespace["tenant_bypass_probe"]

        for endpoint in (ADMIN_PATH, POLL_PATH, RESULT_PATH):
            with app.test_request_context(endpoint):
                self.assertIsNone(check())

        with app.test_request_context(
            "/api/backup-worker/unapproved"
        ):
            self.assertIs(check(), False)


if __name__ == "__main__":
    unittest.main()
