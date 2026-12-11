"""Process-isolated protected Client Excel reading."""

import json
import math
import os
import selectors
import subprocess
import sys

from datetime import date, datetime, time, timedelta
from pathlib import Path
from time import monotonic

from .client_xlsx_reader import ClientXlsxReaderError

from .client_xlsx_worksheet import (
    CLIENT_WORKSHEET_MAX_ROWS,
    CLIENT_WORKSHEET_MAX_COLUMNS,
    CLIENT_WORKSHEET_MAX_CELLS,
)


CLIENT_RUNTIME_MAX_UPLOAD_BYTES = 10 * 1024 * 1024
CLIENT_RUNTIME_MAX_RESPONSE_BYTES = 64 * 1024 * 1024
CLIENT_RUNTIME_TIMEOUT_SECONDS = 60

_RUNTIME_ERROR = "The Excel workbook could not be read."

_PROTOCOL_ERROR = "Invalid Excel reader response."

_WORKER_BOOTSTRAP = """
import importlib
import sys
import types

package_name = "_psp_isolated_client_xlsx"
package = types.ModuleType(package_name)
package.__path__ = [sys.argv[1]]
sys.modules[package_name] = package

runtime = importlib.import_module(
    package_name + ".client_xlsx_runtime"
)

runtime._worker_main()
"""


def _fail(message):

    raise ClientXlsxReaderError(message)


def _validate_payload(payload):

    if not isinstance(payload, bytes) or not payload:
        _fail("Invalid Excel workbook data.")

    if len(payload) > CLIENT_RUNTIME_MAX_UPLOAD_BYTES:
        _fail("Excel workbook upload size limit exceeded.")


def _encode_special(value):

    if type(value) is datetime:

        return {
            "$type": "datetime",
            "value": value.isoformat(),
        }

    if type(value) is date:

        return {
            "$type": "date",
            "value": value.isoformat(),
        }

    if type(value) is time:

        return {
            "$type": "time",
            "value": value.isoformat(),
        }

    if type(value) is timedelta:

        return {
            "$type": "timedelta",
            "value": [
                value.days,
                value.seconds,
                value.microseconds,
            ],
        }

    raise TypeError("Unsupported Excel reader value type.")


def _decode_cell(value):

    if value is None or type(value) in (
        str, int, bool
    ):
        return value

    if type(value) is float:

        if not math.isfinite(value):
            _fail(_PROTOCOL_ERROR)

        return value

    if (
        type(value) is not dict
        or set(value) != {"$type", "value"}
    ):
        _fail(_PROTOCOL_ERROR)

    kind = value["$type"]
    content = value["value"]

    if kind == "timedelta":

        if (
            type(content) is not list
            or len(content) != 3
            or any(type(item) is not int for item in content)
            or not -999_999_999 <= content[0] <= 999_999_999
            or not 0 <= content[1] < 86_400
            or not 0 <= content[2] < 1_000_000
        ):
            _fail(_PROTOCOL_ERROR)

        return timedelta(
            days=content[0],
            seconds=content[1],
            microseconds=content[2],
        )

    if type(content) is not str or len(content) > 64:
        _fail(_PROTOCOL_ERROR)

    if kind == "datetime":
        return datetime.fromisoformat(content)

    if kind == "date":
        return date.fromisoformat(content)

    if kind == "time":
        return time.fromisoformat(content)

    _fail(_PROTOCOL_ERROR)


def _decode_rows(rows):

    if (
        type(rows) is not list
        or len(rows) > CLIENT_WORKSHEET_MAX_ROWS
    ):
        _fail(_PROTOCOL_ERROR)

    if not rows:
        return []

    if type(rows[0]) is not list:
        _fail(_PROTOCOL_ERROR)

    width = len(rows[0])

    if (
        not 1 <= width <= CLIENT_WORKSHEET_MAX_COLUMNS
        or len(rows) * width > CLIENT_WORKSHEET_MAX_CELLS
    ):
        _fail(_PROTOCOL_ERROR)

    for row in rows:

        if type(row) is not list or len(row) != width:
            _fail(_PROTOCOL_ERROR)

        for index, value in enumerate(row):
            row[index] = _decode_cell(value)

    return rows


def _decode_response(payload):

    if (
        not isinstance(payload, (bytes, bytearray))
        or not payload
        or len(payload) > CLIENT_RUNTIME_MAX_RESPONSE_BYTES
    ):
        _fail(_PROTOCOL_ERROR)

    try:

        response = json.loads(payload)

        if type(response) is not dict:
            _fail(_PROTOCOL_ERROR)

        if (
            set(response) == {"ok", "rows"}
            and response["ok"] is True
        ):

            return _decode_rows(response["rows"])

        if (
            set(response) == {"ok", "error"}
            and response["ok"] is False
            and type(response["error"]) is str
            and 1 <= len(response["error"]) <= 256
            and response["error"].isprintable()
        ):

            # This response originates from the trusted local
            # worker's existing safe ClientXlsxReaderError.
            _fail(response["error"])

        _fail(_PROTOCOL_ERROR)

    except ClientXlsxReaderError:
        raise

    except Exception:

        raise ClientXlsxReaderError(
            _PROTOCOL_ERROR
        ) from None


def _write_response(response):
    """Stream a bounded typed JSON response through stdout."""

    encoder = json.JSONEncoder(
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
        default=_encode_special,
    )

    written = 0

    for chunk in encoder.iterencode(response):

        data = chunk.encode("utf-8")

        written += len(data)

        if written > CLIENT_RUNTIME_MAX_RESPONSE_BYTES:

            # A partial response cannot be accepted because
            # the worker exits with a nonzero status.
            raise RuntimeError(
                "Excel worker response limit exceeded."
            )

        sys.stdout.buffer.write(data)

    sys.stdout.buffer.flush()


def _worker_main():
    """Run only inside the isolated child interpreter."""

    from .client_xlsx_reader import read_client_xlsx_rows

    payload = sys.stdin.buffer.read(
        CLIENT_RUNTIME_MAX_UPLOAD_BYTES + 1
    )

    try:

        _validate_payload(payload)

        rows = read_client_xlsx_rows(payload)

    except ClientXlsxReaderError as exc:

        message = str(exc)

        if not (
            1 <= len(message) <= 256
            and message.isprintable()
        ):
            message = _RUNTIME_ERROR

        _write_response({
            "ok": False,
            "error": message,
        })

        return

    _write_response({
        "ok": True,
        "rows": rows,
    })


def _run_bounded_worker(command, payload, service_directory):
    """Exchange workbook data through bounded POSIX pipes."""

    deadline = monotonic() + CLIENT_RUNTIME_TIMEOUT_SECONDS
    response = bytearray()
    pending = memoryview(payload)
    offset = 0
    chunk_size = 64 * 1024

    def remaining():
        duration = deadline - monotonic()

        if duration <= 0:
            raise subprocess.TimeoutExpired(
                command,
                CLIENT_RUNTIME_TIMEOUT_SECONDS,
            )

        return duration

    process = subprocess.Popen(
        command,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        cwd=service_directory,
        env={},
        close_fds=True,
        bufsize=0,
    )

    try:
        if process.stdin is None or process.stdout is None:
            _fail(_RUNTIME_ERROR)

        with selectors.DefaultSelector() as selector:
            os.set_blocking(process.stdin.fileno(), False)
            os.set_blocking(process.stdout.fileno(), False)

            selector.register(
                process.stdin,
                selectors.EVENT_WRITE,
                "input",
            )

            selector.register(
                process.stdout,
                selectors.EVENT_READ,
                "output",
            )

            while selector.get_map():
                events = selector.select(remaining())

                for key, event in events:
                    remaining()

                    if key.data == "input":
                        try:
                            written = os.write(
                                key.fd,
                                pending[
                                    offset:offset + chunk_size
                                ],
                            )
                        except BlockingIOError:
                            continue

                        if written <= 0:
                            _fail(_RUNTIME_ERROR)

                        offset += written

                        if offset == len(pending):
                            selector.unregister(key.fileobj)
                            key.fileobj.close()

                    else:
                        allowed = (
                            CLIENT_RUNTIME_MAX_RESPONSE_BYTES
                            - len(response)
                        )

                        try:
                            data = os.read(
                                key.fd,
                                min(chunk_size, allowed + 1),
                            )
                        except BlockingIOError:
                            continue

                        if not data:
                            selector.unregister(key.fileobj)
                            key.fileobj.close()
                            continue

                        if len(data) > allowed:
                            _fail(_PROTOCOL_ERROR)

                        response.extend(data)

        returncode = process.wait(timeout=remaining())

        if returncode != 0 or offset != len(pending):
            _fail(_RUNTIME_ERROR)

        return response

    finally:
        try:
            if process.poll() is None:
                process.kill()
        finally:
            try:
                for stream in (process.stdin, process.stdout):
                    if stream is not None:
                        stream.close()
            finally:
                process.wait()


def read_client_xlsx_rows_isolated(payload):
    """Read a Client workbook without changing parent warning filters."""

    _validate_payload(payload)

    service_directory = str(
        Path(__file__).resolve().parent
    )

    command = [
        sys.executable,
        "-I",
        "-B",
        "-c",
        _WORKER_BOOTSTRAP,
        service_directory,
    ]

    try:
        response = _run_bounded_worker(
            command,
            payload,
            service_directory,
        )

    except subprocess.TimeoutExpired:
        raise ClientXlsxReaderError(
            "Excel workbook processing time limit exceeded."
        ) from None

    except (OSError, subprocess.SubprocessError):
        raise ClientXlsxReaderError(
            _RUNTIME_ERROR
        ) from None

    return _decode_response(response)
