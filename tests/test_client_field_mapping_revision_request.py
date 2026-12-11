import ast
import re
import unittest

from pathlib import Path
from unittest.mock import MagicMock

from flask import (
    Flask,
    Response,
    abort,
    redirect,
    request,
)

from jinja2 import Environment, StrictUndefined
from werkzeug.datastructures import MultiDict
from werkzeug.exceptions import BadRequest


ROOT = Path(__file__).resolve().parents[1]


class SyntheticImportError(Exception):
    pass


class MappingRevisionRequestTests(unittest.TestCase):

    def setUp(self):

        self.app = Flask(__name__)

        self.token = "A" * 43

        self.validator = MagicMock(
            side_effect=lambda token: token == self.token
        )

        self.import_data = {
            "entity_type": "clients",
            "client_import_revision": 12,
            "headers": ["First Name"],
            "mapping": [],
        }

        self.reader = MagicMock(
            return_value=self.import_data
        )

        self.analyzer = MagicMock()

        self.render = MagicMock(
            return_value=Response("Synthetic mapping")
        )

        self.flash = MagicMock()

        namespace = {
            "request": request,
            "abort": abort,
            "redirect": redirect,
            "url_for": lambda endpoint, **kwargs: "/" + endpoint,
            "flash": self.flash,
            "render_template": self.render,
            "current_spa_id": lambda: 101,
            "current_business_unit_id": lambda: 401,
            "_security_form_csrf_valid": self.validator,
            "_security_form_csrf_token": lambda: self.token,
            "get_import_run_mapping_data": self.reader,
            "get_import_run_records": self.reader,
            "_require_import_run_entity_access": lambda metadata: None,
            "analyze_import_run": self.analyzer,
            "ImportServiceError": SyntheticImportError,
        }

        path = ROOT / "app.py"

        selected = [
            node
            for node in ast.parse(path.read_text()).body
            if isinstance(node, ast.FunctionDef)
            and node.name in {
                "client_import_mapping",
                "import_run_records",
            }
        ]

        self.assertEqual(len(selected), 2)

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

        self.route = namespace["client_import_mapping"]
        self.records_route = namespace["import_run_records"]

    def submit(
        self,
        revisions=("12",),
        tokens=None,
        raw_revisions=False,
    ):

        if tokens is None:
            tokens = (self.token,)

        form = MultiDict([
            ("target_0", "first_name"),
            *[
                ("security_csrf_token", token)
                for token in tokens
            ],
            *[
                (
                    "expected_revision",
                    revision if raw_revisions else
                    "v1:101:401:301:" + revision,
                )
                for revision in revisions
            ],
        ])

        with self.app.test_request_context(
            "/imports/clients/301/mapping",
            method="POST",
            data=form,
        ):

            return self.route(301)

    def test_get_displays_current_revision(self):

        with self.app.test_request_context(
            "/imports/clients/301/mapping",
            method="GET",
        ):

            response = self.route(301)

        self.assertEqual(response.status_code, 200)

        self.reader.assert_called_once_with(
            301,
            spa_id=101,
            business_unit_id=401,
            expected_entity_type="clients",
        )

        self.assertEqual(
            self.render.call_args.kwargs[
                "import_data"
            ]["client_import_revision"],
            12,
        )

        self.assertEqual(
            self.render.call_args.kwargs[
                "import_data"
            ]["client_import_revision_token"],
            "v1:101:401:301:12",
        )

        self.analyzer.assert_not_called()

    def test_invalid_revisions_rejected_before_read(self):

        for revisions in (
            (),
            ("12", "12"),
            ("12", "13"),
            ("",),
            ("0",),
            ("-1",),
            ("+12",),
            ("012",),
            (" 12",),
            ("12 ",),
            ("12.0",),
            ("\u0661",),
            ("9223372036854775808",),
            ("9" * 20,),
        ):

            with self.subTest(revisions=revisions):

                response = self.submit(
                    revisions=revisions
                )

                self.assertEqual(
                    response.status_code, 302
                )

                self.reader.assert_not_called()
                self.analyzer.assert_not_called()

    def test_invalid_csrf_rejected_before_read(self):

        for tokens in (
            (),
            (self.token, self.token),
            ("B" * 43,),
            ("A" * 42,),
        ):

            with self.subTest(tokens=tokens):

                with self.assertRaises(BadRequest):

                    self.submit(tokens=tokens)

                self.reader.assert_not_called()
                self.analyzer.assert_not_called()

    def test_valid_revision_passed_to_locked_service(self):

        for revision in (
            1, 12, 9223372036854775807
        ):

            with self.subTest(revision=revision):

                self.analyzer.reset_mock()

                self.import_data[
                    "client_import_revision"
                ] = revision

                response = self.submit(
                    revisions=(str(revision),)
                )

                self.assertEqual(
                    response.status_code, 302
                )

                self.analyzer.assert_called_once_with(
                    301,
                    spa_id=101,
                    business_unit_id=401,
                    mapping=[{
                        "source_index": 0,
                        "source_header": "First Name",
                        "target_key": "first_name",
                    }],
                    expected_entity_type="clients",
                    expected_revision=revision,
                )

    def test_stale_mapping_rejected_before_analysis(self):

        for revision in (
            "11", "13"
        ):

            with self.subTest(revision=revision):

                response = self.submit(
                    revisions=(revision,)
                )

                self.assertEqual(
                    response.status_code, 302
                )

                self.assertEqual(
                    response.location,
                    "/client_import_mapping",
                )

                self.analyzer.assert_not_called()
                self.render.assert_not_called()

    def test_service_rejection_does_not_rebase_revision(self):

        self.analyzer.side_effect = SyntheticImportError(
            "This Client Import has been updated."
        )

        response = self.submit()

        self.assertEqual(response.status_code, 200)

        self.analyzer.assert_called_once()

        self.assertEqual(
            self.analyzer.call_args.kwargs[
                "expected_revision"
            ],
            12,
        )

        self.assertEqual(
            self.render.call_args.kwargs[
                "import_data"
            ]["client_import_revision"],
            12,
        )

        self.reader.assert_called_once()
        self.flash.assert_called_once()

    def test_wrong_entity_rejected(self):

        self.import_data["entity_type"] = "income"

        response = self.submit()

        self.assertEqual(response.status_code, 302)

        self.analyzer.assert_not_called()
        self.render.assert_not_called()

    def test_template_revision_is_client_only(self):

        template = (
            ROOT / "templates/import_mapping.html"
        ).read_text()

        fragments = re.findall(
            r'\{% if import_data\.entity_type == "clients" %\}'
            r'[\s\S]*?'
            r'\{% endif %\}',
            template,
        )

        matches = [
            fragment for fragment in fragments
            if 'name="expected_revision"' in fragment
        ]

        self.assertEqual(len(matches), 1)

        env = Environment(
            undefined=StrictUndefined,
            autoescape=True,
        )

        env.parse(template)

        fragment = env.from_string(matches[0])

        client_html = fragment.render(
            import_data={
                "entity_type": "clients",
                "client_import_revision": 12,
                "client_import_revision_token": "v1:101:401:301:12",
            }
        )

        self.assertIn(
            'name="expected_revision"',
            client_html,
        )

        self.assertIn(
            'value="v1:101:401:301:12"',
            client_html,
        )

        for entity in (
            "income",
            "expenses",
            "appointments",
            "peachpos_income",
        ):

            with self.subTest(entity=entity):

                html = fragment.render(
                    import_data={
                        "entity_type": entity,
                    }
                )

                self.assertNotIn(
                    'name="expected_revision"',
                    html,
                )


    def test_wrong_scope_rejected_before_mapping_read(self):

        for token in (
            "12",
            "v2:101:401:301:12",
            "v1:102:401:301:12",
            "v1:101:402:301:12",
            "v1:101:401:302:12",
            "v1:0101:401:301:12",
            "v1:101:401:301:12:1",
            "v1:101:401:301:",
        ):

            with self.subTest(token=token):

                response = self.submit(
                    revisions=(token,),
                    raw_revisions=True,
                )

                self.assertEqual(
                    response.status_code, 302
                )

                self.reader.assert_not_called()
                self.analyzer.assert_not_called()

    def test_records_route_scoped_token_generation(self):

        with self.app.test_request_context(
            "/imports/records/301",
            method="GET",
        ):

            response = self.records_route(301)

        self.assertEqual(response.status_code, 200)

        self.assertEqual(
            self.render.call_args.args[0],
            "import_run_clients.html",
        )

        self.assertEqual(
            self.render.call_args.kwargs[
                "import_data"
            ]["client_import_revision_token"],
            "v1:101:401:301:12",
        )

        self.render.reset_mock()

        self.reader.return_value = {
            "entity_type": "income",
        }

        with self.app.test_request_context(
            "/imports/records/301",
            method="GET",
        ):

            response = self.records_route(301)

        self.assertEqual(response.status_code, 200)

        self.assertEqual(
            self.render.call_args.args[0],
            "import_run_records.html",
        )

        self.assertNotIn(
            "client_import_revision_token",
            self.render.call_args.kwargs["import_data"],
        )

        self.render.reset_mock()

        self.reader.return_value = {
            "entity_type": "clients",
            "client_import_revision": None,
        }

        with self.app.test_request_context(
            "/imports/records/301",
            method="GET",
        ):

            response = self.records_route(301)

        self.assertEqual(response.status_code, 302)
        self.render.assert_not_called()

    def test_canonical_scope_helper_boundaries(self):

        from services.client_import_revision import (
            format_client_import_revision_token,
            parse_client_import_revision_token,
        )

        scope = {
            "spa_id": 101,
            "business_unit_id": 401,
            "import_run_id": 301,
        }

        token = format_client_import_revision_token(
            revision=12,
            **scope,
        )

        self.assertEqual(
            token,
            "v1:101:401:301:12",
        )

        self.assertEqual(
            parse_client_import_revision_token(
                [token],
                **scope,
            ),
            12,
        )

        for field in scope:

            for value in (
                None,
                False,
                0,
                -1,
                "0101",
                " 101",
                9223372036854775808,
            ):

                with self.subTest(field=field, value=value):

                    invalid_scope = {
                        **scope,
                        field: value,
                    }

                    self.assertIsNone(
                        format_client_import_revision_token(
                            revision=12,
                            **invalid_scope,
                        )
                    )

                    self.assertIsNone(
                        parse_client_import_revision_token(
                            [token],
                            **invalid_scope,
                        )
                    )

        for values in (
            [],
            [token, token],
            [token, "12"],
            [None],
            [False],
            [12],
            token,
            None,
        ):

            self.assertIsNone(
                parse_client_import_revision_token(
                    values,
                    **scope,
                )
            )


if __name__ == "__main__":
    unittest.main()
