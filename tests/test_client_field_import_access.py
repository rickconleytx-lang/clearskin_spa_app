import ast
import unittest

from pathlib import Path
from unittest.mock import MagicMock

from flask import Flask, request
from werkzeug.exceptions import Forbidden


ROOT = Path(__file__).resolve().parents[1]


class SyntheticImportServiceError(Exception):
    pass


class StopAtReadiness(Exception):
    pass


def load_functions(path, names, namespace):

    tree = ast.parse(path.read_text())

    selected = [
        node for node in tree.body
        if isinstance(node, ast.FunctionDef)
        and node.name in names
    ]

    if len(selected) != len(names):
        raise AssertionError("Expected functions missing")

    for node in selected:
        node.decorator_list = []

    exec(
        compile(
            ast.Module(
                body=selected,
                type_ignores=[],
            ),
            str(path),
            "exec",
        ),
        namespace,
    )


class ClientImportAccessTests(unittest.TestCase):

    def setUp(self):

        self.conn = MagicMock()
        self.conn.autocommit = False

        self.cur = self.conn.cursor.return_value
        self.cur.fetchone.return_value = ("clients",)

        self.events = []

        def readiness(conn, cur):

            self.events.append("readiness")
            raise StopAtReadiness()

        self.namespace = {
            "get_db_connection": lambda: self.conn,
            "ImportServiceError": SyntheticImportServiceError,
            "_client_import_mapping_config": readiness,
        }

        load_functions(
            ROOT / "services/import_service.py",
            {
                "get_import_run_records",
                "get_import_run_mapping_data",
            },
            self.namespace,
        )

        self.scope = {
            "spa_id": 101,
            "business_unit_id": 401,
        }

    def review(self, **kwargs):

        return self.namespace[
            "get_import_run_records"
        ](301, **self.scope, **kwargs)

    def mapping(self, **kwargs):

        return self.namespace[
            "get_import_run_mapping_data"
        ](301, **self.scope, **kwargs)

    def test_review_without_authorization_rejected(self):

        with self.assertRaises(
            SyntheticImportServiceError
        ):
            self.review()

        self.assertEqual(self.events, [])
        self.assertEqual(self.cur.execute.call_count, 1)
        self.conn.close.assert_called_once()

    def test_denied_review_never_reaches_decryption(self):

        def deny(metadata):

            self.assertEqual(
                metadata, {"entity_type": "clients"}
            )

            self.events.append("denied")
            raise Forbidden()

        with self.assertRaises(Forbidden):
            self.review(authorize_entity=deny)

        self.assertEqual(self.events, ["denied"])
        self.assertEqual(self.cur.execute.call_count, 1)

    def test_authorized_review_precedes_readiness(self):

        def allow(metadata):

            self.assertEqual(
                metadata, {"entity_type": "clients"}
            )

            self.events.append("authorized")

        with self.assertRaises(StopAtReadiness):
            self.review(authorize_entity=allow)

        self.assertEqual(
            self.events,
            ["authorized", "readiness"],
        )

    def test_client_mapping_requires_expected_entity(self):

        with self.assertRaises(
            SyntheticImportServiceError
        ):
            self.mapping()

        self.assertEqual(self.events, [])
        self.assertEqual(self.cur.execute.call_count, 1)

    def test_wrong_mapping_type_rejected(self):

        with self.assertRaises(
            SyntheticImportServiceError
        ):
            self.mapping(expected_entity_type="income")

        self.assertEqual(self.events, [])

    def test_correct_mapping_type_reaches_readiness(self):

        with self.assertRaises(StopAtReadiness):
            self.mapping(expected_entity_type="clients")

        self.assertEqual(self.events, ["readiness"])

    def test_client_mapping_rejects_non_client_run(self):

        self.cur.fetchone.return_value = ("income",)

        with self.assertRaises(
            SyntheticImportServiceError
        ):
            self.mapping(expected_entity_type="clients")

        self.assertEqual(self.events, [])

    def test_missing_workspace_run_rejected(self):

        self.cur.fetchone.return_value = None

        with self.assertRaises(
            SyntheticImportServiceError
        ):
            self.review(
                authorize_entity=lambda metadata: (
                    self.events.append("authorized")
                )
            )

        self.assertEqual(self.events, [])


class ImportResponseCacheTests(unittest.TestCase):

    def setUp(self):

        app = Flask(__name__)

        namespace = {"request": request}

        load_functions(
            ROOT / "app.py",
            {"_protect_client_import_response_cache"},
            namespace,
        )

        app.after_request(
            namespace[
                "_protect_client_import_response_cache"
            ]
        )

        app.add_url_rule(
            "/imports/clients",
            "client_import_upload",
            lambda: "synthetic",
        )

        app.add_url_rule(
            "/imports/clients/301/mapping",
            "client_import_mapping",
            lambda: "synthetic",
        )

        app.add_url_rule(
            "/imports/records/301",
            "import_run_records",
            lambda: "synthetic",
        )

        app.add_url_rule(
            "/ordinary",
            "ordinary",
            lambda: "ordinary",
        )

        self.client = app.test_client()

    def test_protected_responses_cannot_be_cached(self):

        for path in (
            "/imports/clients",
            "/imports/clients/301/mapping",
            "/imports/records/301",
        ):

            response = self.client.get(path)

            self.assertEqual(
                response.headers["Cache-Control"],
                "no-store, private, max-age=0",
            )

            self.assertEqual(
                response.headers["Pragma"],
                "no-cache",
            )

            self.assertEqual(
                response.headers["Expires"], "0"
            )

    def test_unrelated_response_unchanged(self):

        response = self.client.get("/ordinary")

        self.assertNotIn(
            "Cache-Control",
            response.headers,
        )

    def test_protected_error_response_not_cached(self):

        response = self.client.get(
            "/imports/clients/nonexistent"
        )

        self.assertEqual(response.status_code, 404)

        self.assertIn(
            "no-store",
            response.headers["Cache-Control"],
        )


if __name__ == "__main__":
    unittest.main()
