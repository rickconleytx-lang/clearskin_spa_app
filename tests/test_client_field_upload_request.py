import ast
import unittest

from pathlib import Path
from unittest.mock import MagicMock

from flask import Flask, Response, abort, redirect, request

from services.client_import_upload import (
    BoundedClientUploadStream,
    ClientImportRequest,
)


ROOT = Path(__file__).resolve().parents[1]

BOUNDARY = "psp-synthetic-strict-upload"


class SyntheticImportError(Exception):
    pass


class ClientUploadRequestTests(unittest.TestCase):

    def setUp(self):

        self.app = Flask(__name__)

        self.app.config["TESTING"] = True

        self.app.request_class = ClientImportRequest

        self.token = "A" * 43

        self.validator = MagicMock(
            side_effect=lambda token: token == self.token
        )

        self.payload = (
            b"First Name,Last Name\nSynthetic,Client\n"
        )

        self.creator = MagicMock(
            side_effect=self.create_synthetic
        )

        self.render = MagicMock(
            return_value=Response("Synthetic upload form")
        )

        self.flash = MagicMock()

        namespace = {
            "request": request,
            "abort": abort,
            "redirect": redirect,
            "url_for": lambda endpoint, **kwargs:
                "/" + endpoint,
            "flash": self.flash,
            "render_template": self.render,
            "session": {"user_id": 901},
            "current_spa_id": lambda: 101,
            "current_business_unit_id": lambda: 401,
            "_security_form_csrf_valid": self.validator,
            "_security_form_csrf_token": lambda: self.token,
            "create_import_run": self.creator,
            "ImportServiceError": SyntheticImportError,
        }

        path = ROOT / "app.py"

        selected = [
            node
            for node in ast.parse(path.read_text()).body
            if isinstance(node, ast.FunctionDef)
            and node.name == "client_import_upload"
        ]

        self.assertEqual(len(selected), 1)

        selected[0].decorator_list = []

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

        self.app.add_url_rule(
            "/imports/clients",
            endpoint="client_import_upload",
            view_func=namespace["client_import_upload"],
            methods=["GET", "POST"],
        )

        self.client = self.app.test_client()

    def create_synthetic(self, uploaded_file, **scope):

        self.assertIsInstance(
            uploaded_file.stream,
            BoundedClientUploadStream,
        )

        self.assertFalse(
            getattr(uploaded_file.stream, "_rolled", False)
        )

        self.assertEqual(
            uploaded_file.stream.read(),
            self.payload,
        )

        self.assertEqual(
            scope,
            {
                "spa_id": 101,
                "business_unit_id": 401,
                "entity_type": "clients",
                "requested_by": 901,
            },
        )

        return {"import_run_id": 301}

    def post(
        self,
        tokens=None,
        files=None,
        extras=(),
    ):

        if tokens is None:

            tokens = (self.token,)

        if files is None:

            files = (
                ("import_file", "synthetic.csv"),
            )

        sections = []

        def text_part(name, value):

            sections.append(
                (
                    f"--{BOUNDARY}\r\n"
                    "Content-Disposition: form-data; "
                    f'name="{name}"\r\n\r\n'
                    f"{value}\r\n"
                ).encode("utf-8")
            )

        for token in tokens:

            text_part(
                "security_csrf_token",
                token,
            )

        for name, value in extras:

            text_part(name, value)

        for name, filename in files:

            sections.append(
                (
                    f"--{BOUNDARY}\r\n"
                    "Content-Disposition: form-data; "
                    f'name="{name}"; '
                    f'filename="{filename}"\r\n'
                    "Content-Type: "
                    "application/octet-stream\r\n\r\n"
                ).encode("ascii")
                + self.payload
                + b"\r\n"
            )

        sections.append(
            f"--{BOUNDARY}--\r\n".encode("ascii")
        )

        return self.client.post(
            "/imports/clients",
            data=b"".join(sections),
            content_type=(
                "multipart/form-data; "
                f"boundary={BOUNDARY}"
            ),
        )

    def test_get_upload_form_preserved(self):

        response = self.client.get(
            "/imports/clients"
        )

        self.assertEqual(response.status_code, 200)
        self.render.assert_called_once()
        self.creator.assert_not_called()
        self.validator.assert_not_called()

    def test_valid_single_file_and_token(self):

        response = self.post()

        self.assertEqual(response.status_code, 302)

        self.assertEqual(
            response.location,
            "/client_import_mapping",
        )

        self.creator.assert_called_once()

        self.validator.assert_called_once_with(
            self.token
        )

    def test_invalid_and_duplicate_tokens(self):

        for tokens in (
            (),
            ("",),
            (self.token, self.token),
            (self.token, "B" * 43),
            ("B" * 43,),
            ("A" * 42,),
            ("A" * 44,),
            ("\u00e9" * 43,),
        ):

            with self.subTest(tokens=tokens):

                response = self.post(tokens=tokens)

                self.assertEqual(
                    response.status_code, 400
                )

                self.creator.assert_not_called()

    def test_missing_duplicate_and_unexpected_files(self):

        for files in (
            (),
            (
                ("import_file", "first.csv"),
                ("import_file", "second.csv"),
            ),
            (
                ("import_file", "synthetic.csv"),
                ("unexpected_file", "other.csv"),
            ),
            (
                ("unexpected_file", "synthetic.csv"),
            ),
            (
                ("import_file", "synthetic.csv"),
                ("security_csrf_token", "other.csv"),
            ),
        ):

            with self.subTest(files=files):

                response = self.post(files=files)

                self.assertEqual(
                    response.status_code, 400
                )

                self.creator.assert_not_called()

    def test_unexpected_text_fields(self):

        for extras in (
            (("unexpected", "synthetic"),),
            (("import_file", "not a file"),),
            (("entity_type", "income"),),
            (("spa_id", "102"),),
            (("business_unit_id", "402"),),
        ):

            with self.subTest(extras=extras):

                response = self.post(extras=extras)

                self.assertEqual(
                    response.status_code, 400
                )

                self.creator.assert_not_called()

    def test_non_multipart_requests_rejected(self):

        response = self.client.post(
            "/imports/clients",
            data={
                "security_csrf_token": self.token,
                "import_file": "synthetic.csv",
            },
        )

        self.assertEqual(response.status_code, 400)

        self.creator.assert_not_called()
        self.validator.assert_not_called()

        response = self.client.post(
            "/imports/clients",
            json={
                "security_csrf_token": self.token,
            },
        )

        self.assertEqual(response.status_code, 400)

        self.creator.assert_not_called()

    def test_empty_filename_handled_safely(self):

        response = self.post(
            files=(("import_file", ""),)
        )

        self.assertEqual(response.status_code, 302)

        self.assertEqual(
            response.location,
            "/client_import_upload",
        )

        self.creator.assert_not_called()
        self.flash.assert_called_once()

    def test_service_validation_error_preserved(self):

        self.creator.side_effect = SyntheticImportError(
            "The selected import file is empty."
        )

        response = self.post()

        self.assertEqual(response.status_code, 200)

        self.creator.assert_called_once()

        self.flash.assert_called_once_with(
            "The selected import file is empty.",
            "error",
        )

        self.render.assert_called_once()


if __name__ == "__main__":
    unittest.main()
