"""Standalone isolated Excel runtime regression tests."""

import importlib
import io
import json
import subprocess
import sys
import types
import unittest
import warnings

from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time, timedelta
from pathlib import Path
from unittest.mock import patch
from time import monotonic

import openpyxl

from test_client_field_xlsx_reader import (
    expected_rows,
    fixture,
    mutate_part,
    set_value,
)


PACKAGE_NAME = "_psp_standalone_xlsx_runtime_tests"

package = types.ModuleType(PACKAGE_NAME)

package.__path__ = [
    str(Path(__file__).resolve().parents[1] / "services")
]

sys.modules[PACKAGE_NAME] = package

runtime = importlib.import_module(
    PACKAGE_NAME + ".client_xlsx_runtime"
)

PREFIX = (
    "{http://schemas.openxmlformats.org/"
    "spreadsheetml/2006/main}"
)


def successful_response(rows):

    return json.dumps(
        {"ok": True, "rows": rows}
    ).encode("utf-8")


def invalid_date_fixture():

    return mutate_part(
        fixture(),
        "xl/worksheets/sheet1.xml",
        lambda root: set_value(root, "B2", "1e100"),
    )


class ClientXlsxRuntimeTests(unittest.TestCase):

    def test_real_isolated_reader_preserves_values(self):

        rows = runtime.read_client_xlsx_rows_isolated(
            fixture()
        )

        self.assertEqual(rows, expected_rows())

    def test_typed_value_roundtrip(self):

        workbook = openpyxl.Workbook(
            iso_dates=True
        )

        duration = timedelta(
            days=1,
            seconds=3661,
            microseconds=125000,
        )

        expected = [
            "000001",
            datetime(2026, 12, 7, 10, 30),
            date(2026, 12, 7),
            time(11, 45, 0, 125000),
            duration,
            True,
            125.75,
            42,
            "#N/A",
            None,
        ]

        try:

            worksheet = workbook.active

            worksheet.append(
                [f"Column {index}" for index in range(10)]
            )

            worksheet.append(
                expected[:-1] + ["=1+1"]
            )

            output = io.BytesIO()

            workbook.save(output)

            rows = runtime.read_client_xlsx_rows_isolated(
                output.getvalue()
            )

        finally:

            workbook.close()

        self.assertEqual(rows[1], expected)

        self.assertEqual(
            [type(value) for value in rows[1]],
            [type(value) for value in expected],
        )

    def test_invalid_workbook_rejected_in_worker(self):

        with self.assertRaises(
            runtime.ClientXlsxReaderError
        ):

            runtime.read_client_xlsx_rows_isolated(
                b"Invalid synthetic workbook"
            )

    def test_reader_boundary_findings_rejected(self):

        with self.assertRaisesRegex(
            runtime.ClientXlsxReaderError,
            "Invalid Excel date or time serial value",
        ):

            runtime.read_client_xlsx_rows_isolated(
                invalid_date_fixture()
            )

        def change(root):

            views = root.find(PREFIX + "bookViews")
            views[0].set("windowWidth", "invalid")

        payload = mutate_part(
            fixture(),
            "xl/workbook.xml",
            change,
        )

        with self.assertRaisesRegex(
            runtime.ClientXlsxReaderError,
            "The Excel workbook could not be read",
        ):

            runtime.read_client_xlsx_rows_isolated(
                payload
            )

    def test_concurrent_parent_warning_isolation(self):

        valid = fixture()
        invalid = invalid_date_fixture()

        def rejected():

            try:

                runtime.read_client_xlsx_rows_isolated(
                    invalid
                )

            except runtime.ClientXlsxReaderError:

                return True

            return False

        with warnings.catch_warnings(record=True) as caught:

            warnings.simplefilter("always")

            before = list(warnings.filters)

            with ThreadPoolExecutor(
                max_workers=2
            ) as executor:

                valid_future = executor.submit(
                    runtime.read_client_xlsx_rows_isolated,
                    valid,
                )

                invalid_future = executor.submit(
                    rejected
                )

                self.assertEqual(
                    valid_future.result(timeout=90),
                    expected_rows(),
                )

                self.assertTrue(
                    invalid_future.result(timeout=90)
                )

            self.assertEqual(
                warnings.filters, before
            )

            warnings.warn(
                "Synthetic parent warning",
                UserWarning,
            )

            self.assertTrue(
                any(
                    str(item.message)
                    == "Synthetic parent warning"
                    for item in caught
                )
            )

    def test_worker_launch_isolated_configuration(self):
        original_popen = subprocess.Popen

        with patch.object(
            runtime.subprocess,
            "Popen",
            wraps=original_popen,
        ) as launch:
            result = runtime.read_client_xlsx_rows_isolated(
                fixture()
            )

        self.assertEqual(result, expected_rows())

        args, kwargs = launch.call_args

        self.assertEqual(
            args[0][:4],
            [sys.executable, "-I", "-B", "-c"],
        )

        self.assertEqual(kwargs["env"], {})
        self.assertEqual(kwargs["stdin"], subprocess.PIPE)
        self.assertEqual(kwargs["stdout"], subprocess.PIPE)
        self.assertEqual(kwargs["stderr"], subprocess.DEVNULL)
        self.assertTrue(kwargs["close_fds"])
        self.assertEqual(kwargs["bufsize"], 0)

        self.assertEqual(
            Path(kwargs["cwd"]),
            Path(runtime.__file__).resolve().parent,
        )

    def test_timeout_and_worker_failure_containment(self):
        marker = "Synthetic private value"

        cases = (
            (
                subprocess.TimeoutExpired(
                    cmd=["synthetic"],
                    timeout=1,
                    output=marker.encode("utf-8"),
                ),
                "Excel workbook processing time limit exceeded.",
            ),
            (
                OSError(marker),
                "The Excel workbook could not be read.",
            ),
        )

        for failure, expected in cases:
            with self.subTest(expected=expected):
                with patch.object(
                    runtime.subprocess,
                    "Popen",
                    side_effect=failure,
                ):
                    with self.assertRaises(
                        runtime.ClientXlsxReaderError
                    ) as raised:
                        runtime.read_client_xlsx_rows_isolated(
                            b"synthetic"
                        )

                self.assertEqual(str(raised.exception), expected)
                self.assertNotIn(marker, str(raised.exception))

        code = (
            "import sys; "
            "sys.stdin.buffer.read(); "
            "sys.stdout.write('Synthetic private value'); "
            "sys.exit(1)"
        )

        with patch.object(
            runtime, "_WORKER_BOOTSTRAP", code
        ):
            with self.assertRaises(
                runtime.ClientXlsxReaderError
            ) as raised:
                runtime.read_client_xlsx_rows_isolated(
                    b"synthetic"
                )

        self.assertEqual(
            str(raised.exception),
            "The Excel workbook could not be read.",
        )

        self.assertNotIn(marker, str(raised.exception))

    def test_invalid_worker_protocol_rejected(self):

        cases = (
            b"",
            b"not-json",
            b"[]",
            b'{"ok":1,"rows":[]}',
            b'{"ok":true,"rows":[[NaN]]}',
            b'{"ok":true,"rows":[[Infinity]]}',
            successful_response([["A"], ["B", "C"]]),
            successful_response([[{"unexpected": "value"}]]),
            successful_response([[{
                "$type": "unknown",
                "value": "Synthetic",
            }]]),
            successful_response([[{
                "$type": "date",
                "value": "invalid",
            }]]),
            successful_response([[{
                "$type": "timedelta",
                "value": [0, 86400, 0],
            }]]),
        )

        for response in cases:

            with self.subTest(response=response):

                with self.assertRaisesRegex(
                    runtime.ClientXlsxReaderError,
                    "Invalid Excel reader response",
                ):

                    runtime._decode_response(response)

    def test_runtime_byte_limits(self):

        with patch.object(
            runtime,
            "CLIENT_RUNTIME_MAX_UPLOAD_BYTES",
            4,
        ), patch.object(
            runtime.subprocess,
            "Popen",
        ) as launch:

            for payload in (
                b"",
                b"12345",
                "not bytes",
                None,
            ):

                with self.assertRaises(
                    runtime.ClientXlsxReaderError
                ):

                    runtime.read_client_xlsx_rows_isolated(
                        payload
                    )

            launch.assert_not_called()

        payload = successful_response([["Synthetic"]])

        with patch.object(
            runtime,
            "CLIENT_RUNTIME_MAX_RESPONSE_BYTES",
            len(payload),
        ):

            self.assertEqual(
                runtime._decode_response(payload),
                [["Synthetic"]],
            )

        with patch.object(
            runtime,
            "CLIENT_RUNTIME_MAX_RESPONSE_BYTES",
            len(payload) - 1,
        ):

            with self.assertRaisesRegex(
                runtime.ClientXlsxReaderError,
                "Invalid Excel reader response",
            ):

                runtime._decode_response(payload)

    def test_runtime_materialization_limits(self):

        payload = successful_response(
            [["A", "B"], ["C", "D"]]
        )

        for name, limit in (
            ("CLIENT_WORKSHEET_MAX_ROWS", 1),
            ("CLIENT_WORKSHEET_MAX_COLUMNS", 1),
            ("CLIENT_WORKSHEET_MAX_CELLS", 3),
        ):

            with self.subTest(name=name):

                with patch.object(
                    runtime, name, limit
                ):

                    with self.assertRaisesRegex(
                        runtime.ClientXlsxReaderError,
                        "Invalid Excel reader response",
                    ):

                        runtime._decode_response(payload)

        with patch.multiple(
            runtime,
            CLIENT_WORKSHEET_MAX_ROWS=2,
            CLIENT_WORKSHEET_MAX_COLUMNS=2,
            CLIENT_WORKSHEET_MAX_CELLS=4,
        ):

            self.assertEqual(
                runtime._decode_response(payload),
                [["A", "B"], ["C", "D"]],
            )

        self.assertEqual(
            runtime._decode_response(
                successful_response([])
            ),
            [],
        )


    def _synthetic_worker(
        self, code, payload=b"synthetic",
        limit=4096, timeout=3,
    ):
        processes = []
        original_popen = subprocess.Popen

        def launch(*args, **kwargs):
            process = original_popen(*args, **kwargs)
            processes.append(process)
            return process

        try:
            with patch.multiple(
                runtime,
                _WORKER_BOOTSTRAP=code,
                CLIENT_RUNTIME_MAX_RESPONSE_BYTES=limit,
                CLIENT_RUNTIME_TIMEOUT_SECONDS=timeout,
            ), patch.object(
                runtime.subprocess,
                "Popen",
                side_effect=launch,
            ):
                return runtime.read_client_xlsx_rows_isolated(
                    payload
                )

        finally:
            self.assertEqual(len(processes), 1)

            for process in processes:
                self.assertIsNotNone(process.returncode)
                self.assertIsNotNone(process.poll())
                self.assertTrue(process.stdin.closed)
                self.assertTrue(process.stdout.closed)

    def test_parent_exact_response_limit(self):
        response = successful_response([["Synthetic"]])

        code = (
            "import sys; "
            "sys.stdin.buffer.read(); "
            "sys.stdout.buffer.write(" + repr(response) + ")"
        )

        self.assertEqual(
            self._synthetic_worker(
                code, limit=len(response)
            ),
            [["Synthetic"]],
        )

    def test_parent_response_overflow_terminates_worker(self):
        code = (
            "import sys, time; "
            "sys.stdin.buffer.read(); "
            "sys.stdout.buffer.write(b'x' * 4097); "
            "sys.stdout.buffer.flush(); "
            "time.sleep(30)"
        )

        started = monotonic()

        with self.assertRaisesRegex(
            runtime.ClientXlsxReaderError,
            "Invalid Excel reader response",
        ):
            self._synthetic_worker(code, limit=4096)

        self.assertLess(monotonic() - started, 5)

    def test_parent_stalled_pipe_timeout(self):
        code = (
            "import time; time.sleep(30)"
        )

        started = monotonic()

        with self.assertRaisesRegex(
            runtime.ClientXlsxReaderError,
            "processing time limit exceeded",
        ):
            self._synthetic_worker(
                code,
                payload=b'x' * (256 * 1024),
                timeout=0.5,
            )

        self.assertLess(monotonic() - started, 5)

    def test_parent_stdout_closed_worker_timeout(self):
        response = successful_response([["Synthetic"]])

        code = (
            "import os, sys, time; "
            "sys.stdin.buffer.read(); "
            "sys.stdout.buffer.write(" + repr(response) + "); "
            "sys.stdout.buffer.flush(); "
            "os.close(1); "
            "time.sleep(30)"
        )

        started = monotonic()

        with self.assertRaisesRegex(
            runtime.ClientXlsxReaderError,
            "processing time limit exceeded",
        ):
            self._synthetic_worker(code, timeout=0.5)

        self.assertLess(monotonic() - started, 5)

    def test_parent_duplex_pipe_communication(self):
        code = (
            "import json, sys; "
            "response=json.dumps("
            "{'ok':True,'rows':[['x'*262144]]}"
            ").encode('utf-8'); "
            "sys.stdout.buffer.write(response); "
            "sys.stdout.buffer.flush(); "
            "assert sys.stdin.buffer.read()==b'y'*262144"
        )

        result = self._synthetic_worker(
            code,
            payload=b'y' * 262144,
            limit=512 * 1024,
            timeout=5,
        )

        self.assertEqual(result, [["x" * 262144]])

    def test_parent_early_input_close_rejected(self):
        code = (
            "import os, sys; "
            "os.close(0); "
            "sys.stdout.buffer.write("
            "b'{\"ok\":true,\"rows\":[]}'"
            ")"
        )

        with self.assertRaisesRegex(
            runtime.ClientXlsxReaderError,
            "The Excel workbook could not be read",
        ):
            self._synthetic_worker(
                code,
                payload=b'x' * (1024 * 1024),
            )


if __name__ == "__main__":
    unittest.main()
