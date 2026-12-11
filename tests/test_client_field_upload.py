import unittest

from unittest.mock import patch

from flask import Flask, jsonify, request
from werkzeug.exceptions import RequestEntityTooLarge

from services.client_import_upload import (
    BoundedClientUploadStream,
    ClientImportRequest,
    CLIENT_UPLOAD_MAX_BYTES,
    CLIENT_UPLOAD_MAX_REQUEST_BYTES,
)


BOUNDARY = "psp-synthetic-upload-boundary"


def multipart(payload, extra_parts=0):

    body = (
        f"--{BOUNDARY}\r\n"
        'Content-Disposition: form-data; '
        'name="security_csrf_token"\r\n\r\n'
        "synthetic-token\r\n"
        f"--{BOUNDARY}\r\n"
        'Content-Disposition: form-data; '
        'name="import_file"; '
        'filename="synthetic.csv"\r\n'
        "Content-Type: text/csv\r\n\r\n"
    ).encode("ascii")

    body += payload + b"\r\n"

    for index in range(extra_parts):

        body += (
            f"--{BOUNDARY}\r\n"
            f'Content-Disposition: form-data; '
            f'name="extra_{index}"\r\n\r\n'
            "synthetic\r\n"
        ).encode("ascii")

    body += f"--{BOUNDARY}--\r\n".encode("ascii")

    return body


class ClientUploadProtectionTests(unittest.TestCase):

    def setUp(self):

        self.app = Flask(__name__)
        self.app.config["TESTING"] = True
        self.app.request_class = ClientImportRequest

        @self.app.before_request
        def simulate_early_form_access():

            if request.method == "POST":

                request.form.get("security_csrf_token")

        def inspect_upload():

            uploaded = request.files["import_file"]
            stream = uploaded.stream

            return jsonify({
                "bytes": len(stream.read()),
                "memory_only": isinstance(
                    stream,
                    BoundedClientUploadStream,
                ),
                "rolled_to_disk": bool(
                    getattr(stream, "_rolled", False)
                ),
            })

        self.app.add_url_rule(
            "/imports/clients",
            endpoint="client_import_upload",
            view_func=inspect_upload,
            methods=["POST"],
        )

        self.app.add_url_rule(
            "/imports/income",
            endpoint="income_import_upload",
            view_func=inspect_upload,
            methods=["POST"],
        )

        self.client = self.app.test_client()

    def post(self, payload, path="/imports/clients",
             extra_parts=0):

        return self.client.post(
            path,
            data=multipart(
                payload,
                extra_parts=extra_parts,
            ),
            content_type=(
                "multipart/form-data; "
                f"boundary={BOUNDARY}"
            ),
        )

    def test_small_upload_uses_memory(self):

        response = self.post(b"First Name\nSynthetic")

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json["memory_only"])
        self.assertFalse(response.json["rolled_to_disk"])

    def test_large_upload_bypasses_default_spooling(self):

        payload = b"A" * (700 * 1024)

        with patch(
            "werkzeug.wrappers.request.default_stream_factory",
            side_effect=AssertionError(
                "Default temporary stream invoked"
            ),
        ):

            response = self.post(payload)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json["bytes"], len(payload)
        )
        self.assertTrue(response.json["memory_only"])
        self.assertFalse(response.json["rolled_to_disk"])

    def test_exact_file_limit_is_accepted(self):

        response = self.post(
            b"A" * CLIENT_UPLOAD_MAX_BYTES
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json["bytes"],
            CLIENT_UPLOAD_MAX_BYTES,
        )

    def test_oversized_file_is_rejected(self):

        response = self.post(
            b"A" * (CLIENT_UPLOAD_MAX_BYTES + 1)
        )

        self.assertEqual(response.status_code, 413)

    def test_total_request_limit_is_rejected(self):

        response = self.post(
            b"A" * CLIENT_UPLOAD_MAX_REQUEST_BYTES
        )

        self.assertEqual(response.status_code, 413)

    def test_excessive_multipart_sections_rejected(self):

        response = self.post(
            b"Synthetic",
            extra_parts=7,
        )

        self.assertEqual(response.status_code, 413)

    def test_existing_stricter_limit_preserved(self):

        self.app.config["MAX_CONTENT_LENGTH"] = 1024

        response = self.post(b"A" * 2048)

        self.assertEqual(response.status_code, 413)

    def test_non_client_upload_uses_original_stream(self):

        response = self.post(
            b"A" * (700 * 1024),
            path="/imports/income",
        )

        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json["memory_only"])
        self.assertTrue(response.json["rolled_to_disk"])

    def test_stream_enforces_actual_written_length(self):

        with BoundedClientUploadStream() as stream:

            stream.write(
                b"A" * CLIENT_UPLOAD_MAX_BYTES
            )

            with self.assertRaises(
                RequestEntityTooLarge
            ):

                stream.write(b"B")

            self.assertEqual(
                stream.tell(),
                CLIENT_UPLOAD_MAX_BYTES,
            )


if __name__ == "__main__":
    unittest.main()
