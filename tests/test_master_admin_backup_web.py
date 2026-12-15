import ast
import secrets
import time
import unittest

from functools import wraps
from pathlib import Path
from unittest.mock import MagicMock, patch
from uuid import uuid4

from flask import (
    Flask,
    flash,
    redirect,
    session,
    url_for,
)

from jinja2 import (
    ChoiceLoader,
    DictLoader,
    FileSystemLoader,
)

from services.master_admin_backup_web import (
    register_master_admin_backup_web,
)


MODULE = "services.master_admin_backup_web"
URL = "/master-admin/system-backup"


class BackupWebTest(unittest.TestCase):

    def setUp(self):
        app = Flask(__name__)
        app.secret_key = "synthetic-test-only"
        app.config["TESTING"] = True

        app.jinja_loader = ChoiceLoader([
            DictLoader({
                "base.html":
                    "{% block content %}{% endblock %}"
            }),
            FileSystemLoader("templates"),
        ])

        app.add_url_rule(
            "/master-admin",
            "master_admin_home",
            lambda: "Dashboard",
        )

        app.add_url_rule(
            "/login", "login", lambda: "Login"
        )

        app.add_url_rule(
            "/", "home", lambda: "Home"
        )

        tree = ast.parse(
            Path("app.py").read_text(encoding="utf-8")
        )

        functions = {
            node.name: node
            for node in tree.body
            if isinstance(node, ast.FunctionDef)
        }

        names = (
            "login_required",
            "master_admin_required",
            "_security_form_csrf_token",
            "_security_form_csrf_valid",
        )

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
                "backup_web_auth_test",
                "exec",
            ),
            namespace,
        )

        self.connection = MagicMock()

        self.cur = (
            self.connection.cursor.return_value
            .__enter__.return_value
        )

        self.cur.fetchone.return_value = (
            "master_admin", True, False
        )

        register_master_admin_backup_web(
            app,
            get_connection=lambda: self.connection,
            login_required=namespace["login_required"],
            master_admin_required=(
                namespace["master_admin_required"]
            ),
            csrf_token=(
                namespace["_security_form_csrf_token"]
            ),
            csrf_valid=(
                namespace["_security_form_csrf_valid"]
            ),
        )

        self.client = app.test_client()

    def authenticate(self, role="master_admin"):
        with self.client.session_transaction() as data:
            data["user_id"] = 42
            data["role"] = role

    def test_authorization_and_csrf(self):
        self.assertEqual(
            self.client.get(URL).status_code,
            302,
        )

        self.authenticate("business_owner")

        self.assertEqual(
            self.client.get(URL).status_code,
            302,
        )

        self.authenticate()

        response = self.client.post(
            URL,
            data={
                "csrf_token": "invalid",
                "idempotency_key": str(uuid4()),
                "confirm_backup": "yes",
            },
        )

        self.assertEqual(response.status_code, 403)

        self.connection.cursor.assert_not_called()

        self.cur.fetchone.return_value = (
            "business_owner", True, False
        )

        self.assertEqual(
            self.client.get(URL).status_code,
            403,
        )

    def test_dashboard_and_manual_request(self):
        self.authenticate()

        with (
            patch(
                f"{MODULE}.read_backup_monitoring_summary",
                return_value={
                    "status": "green",
                    "status_text": "Healthy",
                    "sources": [],
                },
            ),
            patch(
                f"{MODULE}._worker_settings",
                return_value=("test-imac", b"test"),
            ),
            patch(
                f"{MODULE}._worker_state",
                return_value={
                    "configured": True,
                    "online": True,
                    "status": "idle",
                    "last_seen_at": None,
                },
            ),
            patch(
                f"{MODULE}.read_backup_request_history",
                return_value=[],
            ),
            patch(
                f"{MODULE}.read_system_backup_history",
                return_value={
                    "items": [],
                    "kind": "all",
                    "limit": 50,
                    "offset": 0,
                    "has_more": False,
                    "history_days": 365,
                },
            ),
            patch(
                f"{MODULE}.create_backup_request",
                return_value=({}, True),
            ) as create,
        ):
            response = self.client.get(URL)

            self.assertEqual(response.status_code, 200)

            self.assertIn(
                b"Start Manual Backup",
                response.data,
            )

            self.assertIn(
                b"Nightly Backup Health",
                response.data,
            )

            self.assertIn(
                b"System Backup History",
                response.data,
            )

            self.assertEqual(
                response.headers["Cache-Control"],
                "no-store",
            )

            with self.client.session_transaction() as data:
                token = data["_security_form_csrf"]["token"]

            key = str(uuid4())

            response = self.client.post(
                URL,
                data={
                    "csrf_token": token,
                    "idempotency_key": key,
                    "confirm_backup": "yes",
                },
            )

            self.assertEqual(response.status_code, 303)

            self.assertEqual(
                create.call_args.kwargs["requested_by"],
                "42",
            )

            self.assertEqual(
                create.call_args.kwargs["request_source"],
                "web",
            )

            self.assertEqual(
                create.call_args.kwargs["idempotency_key"],
                key,
            )


if __name__ == "__main__":
    unittest.main()
