"""Bounded, memory-only multipart streams for Client imports."""

from io import BytesIO

from flask import Request
from werkzeug.exceptions import RequestEntityTooLarge


CLIENT_UPLOAD_MAX_BYTES = 10 * 1024 * 1024

CLIENT_UPLOAD_MAX_REQUEST_BYTES = (
    CLIENT_UPLOAD_MAX_BYTES + 64 * 1024
)

CLIENT_UPLOAD_MAX_PARTS = 8


class BoundedClientUploadStream(BytesIO):
    """Prevent client upload streams from spilling to disk."""

    def write(self, value):

        if self.tell() + len(value) > CLIENT_UPLOAD_MAX_BYTES:

            raise RequestEntityTooLarge()

        return super().write(value)


class ClientImportRequest(Request):
    """Retain normal Flask behavior outside Client uploads."""

    def _is_protected_client_upload(self):

        return (
            self.method == "POST"
            and (
                self.path == "/imports/clients"
                or self.endpoint == "client_import_upload"
            )
        )

    @Request.max_content_length.getter
    def max_content_length(self):

        configured_limit = super().max_content_length

        if not self._is_protected_client_upload():

            return configured_limit

        if configured_limit is None:

            return CLIENT_UPLOAD_MAX_REQUEST_BYTES

        return min(
            configured_limit,
            CLIENT_UPLOAD_MAX_REQUEST_BYTES,
        )

    @Request.max_form_parts.getter
    def max_form_parts(self):

        configured_limit = super().max_form_parts

        if not self._is_protected_client_upload():

            return configured_limit

        if configured_limit is None:

            return CLIENT_UPLOAD_MAX_PARTS

        return min(
            configured_limit,
            CLIENT_UPLOAD_MAX_PARTS,
        )

    def _get_file_stream(
        self,
        total_content_length,
        content_type,
        filename=None,
        content_length=None,
    ):

        if not self._is_protected_client_upload():

            return super()._get_file_stream(
                total_content_length,
                content_type,
                filename=filename,
                content_length=content_length,
            )

        if (
            total_content_length is not None
            and total_content_length
                > self.max_content_length
        ):

            raise RequestEntityTooLarge()

        if (
            content_length is not None
            and content_length > CLIENT_UPLOAD_MAX_BYTES
        ):

            raise RequestEntityTooLarge()

        return BoundedClientUploadStream()
