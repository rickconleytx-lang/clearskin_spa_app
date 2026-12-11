import ast
import unittest

from pathlib import Path
from unittest.mock import MagicMock

from flask import Flask, request, redirect
from werkzeug.datastructures import MultiDict


class SyntheticImportError(Exception):
    pass


class ImportActionCsrfTests(unittest.TestCase):

    def setUp(self):

        self.app = Flask(__name__)

        self.token = "A" * 43

        self.validator = MagicMock(
            side_effect=lambda value: value == self.token
        )

        self.single = MagicMock(return_value={
            "review_decision": "approved",
        })

        self.bulk = MagicMock(return_value={
            "discarded_rows": 1,
        })

        self.packet = MagicMock(return_value={
            "run_status": "completed",
        })

        self.namespace = {
            "request": request,
            "redirect": redirect,
            "url_for": lambda *args, **kwargs: "/review",
            "flash": MagicMock(),
            "current_spa_id": lambda: 101,
            "current_business_unit_id": lambda: 401,
            "_security_form_csrf_valid": self.validator,
            "ImportServiceError": SyntheticImportError,
            "update_client_import_review_decision":
                self.single,
            "discard_client_import_review_rows":
                self.bulk,
            "process_client_import_packet":
                self.packet,
        }

        self.routes = {
            "client_import_review_row": (
                (301, 501),
                self.single,
            ),
            "client_import_bulk_review": (
                (301,),
                self.bulk,
            ),
            "client_import_approved_rows": (
                (301,),
                self.packet,
            ),
        }

        path = Path(__file__).resolve().parents[1] / "app.py"

        tree = ast.parse(path.read_text())

        selected = [
            node for node in tree.body
            if isinstance(node, ast.FunctionDef)
            and node.name in self.routes
        ]

        self.assertEqual(len(selected), 3)

        for node in selected:
            node.decorator_list = []

        exec(
            compile(
                ast.Module(body=selected, type_ignores=[]),
                str(path),
                "exec",
            ),
            self.namespace,
        )

    def check_routes(
        self,
        tokens,
        allowed,
        validator_called,
        revisions=("12",),
        raw_revisions=False,
    ):

        for name, (arguments, service) in self.routes.items():

            with self.subTest(route=name):

                self.validator.reset_mock()

                for mock in (
                    self.single,
                    self.bulk,
                    self.packet,
                ):
                    mock.reset_mock()

                form = MultiDict([
                    ("decision", "approved"),
                    ("bulk_action", "discard_all_remaining"),
                    *[
                        (
                            "expected_revision",
                            revision if raw_revisions else
                            "v1:101:401:301:" + revision,
                        )
                        for revision in revisions
                    ],
                    *[
                        ("security_csrf_token", token)
                        for token in tokens
                    ],
                ])

                with self.app.test_request_context(
                    "/synthetic",
                    method="POST",
                    data=form,
                ):

                    response = self.namespace[name](
                        *arguments
                    )

                self.assertEqual(
                    response.status_code, 302
                )

                if allowed:
                    service.assert_called_once()
                    self.assertEqual(
                        service.call_args.kwargs["expected_revision"],
                        int(revisions[0]),
                    )
                else:
                    service.assert_not_called()

                for other in (
                    self.single,
                    self.bulk,
                    self.packet,
                ):

                    if other is not service:
                        other.assert_not_called()

                if validator_called:

                    self.validator.assert_called_once_with(
                        tokens[0]
                    )

                else:
                    self.validator.assert_not_called()

    def test_missing_and_duplicate_tokens(self):

        for tokens in (
            [],
            [self.token, self.token],
            [self.token, "B" * 43],
        ):

            self.check_routes(
                tokens,
                allowed=False,
                validator_called=False,
            )

    def test_malformed_tokens(self):

        for token in (
            "",
            "A" * 42,
            "A" * 44,
            "\u00e9" + "A" * 42,
        ):

            self.check_routes(
                [token],
                allowed=False,
                validator_called=False,
            )

    def test_incorrect_token(self):

        self.check_routes(
            ["B" * 43],
            allowed=False,
            validator_called=True,
        )

    def test_valid_single_token(self):

        self.check_routes(
            [self.token],
            allowed=True,
            validator_called=True,
        )


    def test_missing_and_duplicate_revisions(self):

        for revisions in (
            (),
            ("12", "12"),
            ("12", "13"),
        ):

            self.check_routes(
                [self.token],
                allowed=False,
                validator_called=True,
                revisions=revisions,
            )

    def test_invalid_revision_strings(self):

        for revision in (
            "",
            "0",
            "-1",
            "+12",
            "012",
            " 12",
            "12 ",
            "12.0",
            "\u0661",
            "9223372036854775808",
            "9" * 20,
        ):

            with self.subTest(revision=revision):

                self.check_routes(
                    [self.token],
                    allowed=False,
                    validator_called=True,
                    revisions=(revision,),
                )

    def test_valid_revision_boundaries(self):

        for revision in (
            "1",
            "12",
            "9223372036854775807",
        ):

            self.check_routes(
                [self.token],
                allowed=True,
                validator_called=True,
                revisions=(revision,),
            )

    def test_all_client_review_forms_submit_revision(self):

        import re

        path = (
            Path(__file__).resolve().parents[1]
            / "templates/import_run_clients.html"
        )

        forms = re.findall(
            r"<form\b[\s\S]*?</form>",
            path.read_text(),
            flags=re.IGNORECASE,
        )

        self.assertEqual(len(forms), 5)

        for form in forms:

            self.assertEqual(
                form.count('name="security_csrf_token"'), 1
            )

            self.assertEqual(
                form.count('name="expected_revision"'), 1
            )

            self.assertIn(
                'value="{{ import_data.client_import_revision_token }}"',
                form,
            )


    def test_wrong_scope_and_legacy_revision_tokens_rejected(self):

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

                self.check_routes(
                    [self.token],
                    allowed=False,
                    validator_called=True,
                    revisions=(token,),
                    raw_revisions=True,
                )


if __name__ == "__main__":
    unittest.main()
