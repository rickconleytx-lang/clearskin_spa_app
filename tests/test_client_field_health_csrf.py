"""Client health CSRF regression tests.

Load actual route and security helper definitions without
importing the full PSP application or accessing a database.
"""

import ast
import secrets
import time
import unittest

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

from flask import (
    Flask,
    flash,
    redirect,
    request,
    session,
    url_for,
)

from werkzeug.datastructures import MultiDict


class ClientHealthCSRFTests(unittest.TestCase):

    @classmethod
    def setUpClass(cls):

        root = Path(__file__).resolve().parents[1]

        tree = ast.parse(
            (root / "app.py").read_text()
        )

        names = {
            "client_health_profile",
            "_security_form_csrf_token",
            "_security_form_csrf_valid",
        }

        nodes = [
            node for node in tree.body
            if isinstance(node, ast.FunctionDef)
            and node.name in names
        ]

        if len(nodes) != 3:
            raise RuntimeError("Unexpected security source.")

        route = next(
            node for node in nodes
            if node.name == "client_health_profile"
        )

        decorators = {
            ast.unparse(node)
            for node in route.decorator_list
        }

        if not {
            "login_required",
            "spa_required",
        }.issubset(decorators):
            raise RuntimeError(
                "Expected authorization decorators missing."
            )

        route.decorator_list = []

        cls.code = compile(
            ast.fix_missing_locations(
                ast.Module(body=nodes, type_ignores=[])
            ),
            "<isolated-health-csrf>",
            "exec",
        )

        cls.template = (
            root / "templates/client_health_profile.html"
        ).read_text()

    def setUp(self):

        app = Flask(__name__)
        app.secret_key = secrets.token_bytes(32)
        app.config["TESTING"] = True

        self.app = app
        self.rendered = {}

        self.conn = MagicMock()
        self.conn.autocommit = False

        self.cur = self.conn.cursor.return_value.__enter__.return_value

        self.cur.fetchall.return_value = []

        self.db = Mock(return_value=self.conn)

        readiness = patch(
            "services.client_field_readiness."
            "require_client_encryption_ready",
            return_value=object(),
        )

        readiness.start()
        self.addCleanup(readiness.stop)

        def capture_template(name, **context):

            self.rendered.clear()
            self.rendered.update(context)

            return "Synthetic client form"

        namespace = {
            "app": app,
            "os": SimpleNamespace(environ={}),
            "session": session,
            "request": request,
            "flash": flash,
            "redirect": redirect,
            "url_for": url_for,
            "secrets": secrets,
            "time": time,
            "get_db_connection": self.db,
            "current_spa_id": lambda: 101,
            "current_business_unit_id": lambda: 401,
            "render_template": capture_template,
            "get_client_information_labels": (
                lambda *args, **kwargs: {}
            ),
        }

        exec(self.code, namespace)

        app.add_url_rule(
            "/client_health_profile/<int:client_id>",
            endpoint="client_health_profile",
            view_func=namespace["client_health_profile"],
            methods=["GET", "POST"],
        )

        app.add_url_rule(
            "/clients",
            endpoint="clients_home",
            view_func=lambda: "Synthetic clients home",
        )

        self.browser = app.test_client()

        with self.browser.session_transaction() as sess:
            sess["user_id"] = 1001

        self.path = "/client_health_profile/202"

    def prepare_database_read(self):

        self.cur.fetchone.side_effect = [
            (202, "Synthetic", "Client", 101, 401),
            None,
        ]

    def open_form(self):

        self.prepare_database_read()

        response = self.browser.get(self.path)

        self.assertEqual(response.status_code, 200)

        token = self.rendered["security_csrf_token"]

        self.assertEqual(len(token), 43)

        self.db.reset_mock()
        self.cur.reset_mock()

        return token

    def assert_rejected(self, data, browser=None):

        browser = browser or self.browser

        response = browser.post(
            self.path,
            data=data,
        )

        self.assertEqual(response.status_code, 302)
        self.assertTrue(
            response.location.endswith("/clients")
        )

        self.db.assert_not_called()

    def test_get_issues_authenticated_form_token(self):

        token = self.open_form()

        with self.browser.session_transaction() as sess:

            record = sess["_security_form_csrf"]

            self.assertEqual(record["token"], token)
            self.assertEqual(record["user_id"], 1001)

        self.assertIn(
            'name="security_csrf_token"',
            self.template,
        )

        self.assertIn(
            'value="{{ security_csrf_token }}"',
            self.template,
        )

    def test_valid_token_reaches_revision_guard(self):

        token = self.open_form()

        self.prepare_database_read()

        response = self.browser.post(
            self.path,
            data={"security_csrf_token": token},
        )

        # Valid CSRF permits database access.
        # Missing revision still prevents any save.

        self.db.assert_called_once()

        self.assertEqual(response.status_code, 302)

        self.assertIn(
            "/client_health_profile/202",
            response.location,
        )

        self.conn.commit.assert_not_called()

    def test_missing_token_rejected(self):

        self.open_form()
        self.assert_rejected({})

    def test_empty_token_rejected(self):

        self.open_form()

        self.assert_rejected({
            "security_csrf_token": "",
        })

    def test_invalid_token_rejected(self):

        self.open_form()

        self.assert_rejected({
            "security_csrf_token": secrets.token_urlsafe(32),
        })

    def test_duplicate_token_rejected(self):

        token = self.open_form()

        self.assert_rejected(MultiDict([
            ("security_csrf_token", token),
            ("security_csrf_token", token),
        ]))

    def test_non_ascii_token_rejected(self):

        self.open_form()

        self.assert_rejected({
            "security_csrf_token": "\u00f1" * 43,
        })

    def test_cross_browser_token_rejected(self):

        token = self.open_form()

        other_browser = self.app.test_client()

        with other_browser.session_transaction() as sess:
            sess["user_id"] = 1001

        self.assert_rejected(
            {"security_csrf_token": token},
            browser=other_browser,
        )

    def test_changed_user_token_rejected(self):

        token = self.open_form()

        with self.browser.session_transaction() as sess:
            sess["user_id"] = 1002

        self.assert_rejected({
            "security_csrf_token": token,
        })


if __name__ == "__main__":
    unittest.main(verbosity=2)
