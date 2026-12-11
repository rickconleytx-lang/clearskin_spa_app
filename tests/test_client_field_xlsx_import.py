"""Client XLSX import integration regressions."""

import ast
import csv
import hashlib
import importlib
import io
import re
import sys
import types
import unittest

from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from unittest.mock import patch

from openpyxl import load_workbook
from werkzeug.datastructures import FileStorage

from test_client_field_xlsx_reader import (
    fixture,
    mutate_part,
    set_value,
)


ROOT = Path(__file__).resolve().parents[1]
PACKAGE_NAME = "_psp_client_xlsx_import_tests"

package = types.ModuleType(PACKAGE_NAME)
package.__path__ = [str(ROOT / "services")]

sys.modules[PACKAGE_NAME] = package

runtime = importlib.import_module(
    PACKAGE_NAME + ".client_xlsx_runtime"
)


def parser_namespace():

    path = ROOT / "services/import_service.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))

    selected_names = {
        "ImportServiceError",
        "validate_import_upload",
        "_clean_cell_value",
        "_trim_trailing_empty",
        "_parse_xlsx",
        "_parse_client_xlsx",
        "_parse_client_csv",
        "parse_import_upload",
    }

    definitions = {
        node.name: node
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.ClassDef))
        and node.name in selected_names
    }

    if set(definitions) != selected_names:
        raise RuntimeError("Actual parser definitions unavailable.")

    constants = {}

    for node in tree.body:

        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and node.targets[0].id.startswith("IMPORT_")
        ):

            constants[node.targets[0].id] = node

    selected_constants = set()
    pending = list(definitions.values())

    while pending:

        node = pending.pop()

        for item in ast.walk(node):

            if (
                isinstance(item, ast.Name)
                and isinstance(item.ctx, ast.Load)
                and item.id in constants
                and item.id not in selected_constants
            ):

                selected_constants.add(item.id)
                pending.append(constants[item.id])

    selected_ids = {
        id(node) for node in definitions.values()
    }

    selected_ids.update(
        id(constants[name])
        for name in selected_constants
    )

    selected = ast.Module(
        body=[
            node for node in tree.body
            if id(node) in selected_ids
        ],
        type_ignores=[],
    )

    namespace = {
        "__name__": PACKAGE_NAME + ".parser",
        "__package__": PACKAGE_NAME,
        "__file__": str(path),
        "csv": csv,
        "hashlib": hashlib,
        "io": io,
        "re": re,
        "Path": Path,
        "date": date,
        "datetime": datetime,
        "Decimal": Decimal,
        "InvalidOperation": InvalidOperation,
        "load_workbook": load_workbook,
    }

    exec(
        compile(selected, str(path), "exec"),
        namespace,
    )

    return namespace


class ClientXlsxImportTests(unittest.TestCase):

    def setUp(self):

        self.ns = parser_namespace()
        self.parse = self.ns["parse_import_upload"]
        self.error = self.ns["ImportServiceError"]

    def parse_upload(
        self, payload, protected=True,
        filename="synthetic.xlsx",
    ):

        incoming = FileStorage(
            stream=io.BytesIO(payload),
            filename=filename,
        )

        try:

            return self.parse(
                incoming,
                protected_client=protected,
            )

        finally:

            incoming.close()

    def test_valid_protected_xlsx_normalization(self):

        payload = fixture()

        with patch.object(
            runtime,
            "read_client_xlsx_rows_isolated",
            wraps=runtime.read_client_xlsx_rows_isolated,
        ) as protected_reader:

            result = self.parse_upload(payload)

            protected_reader.assert_called_once_with(payload)

        legacy = self.parse_upload(
            payload,
            protected=False,
        )

        self.assertEqual(result, legacy)

        self.assertEqual(
            result["headers"],
            ["Reference", "Date", "Amount"],
        )

        self.assertEqual(result["filename"], "synthetic.xlsx")
        self.assertEqual(result["extension"], "xlsx")
        self.assertEqual(result["row_count"], 2)
        self.assertEqual(result["column_count"], 3)

        clean = self.ns["_clean_cell_value"]

        self.assertEqual(
            result["rows"],
            [
                {
                    "row_number": 2,
                    "values": [
                        "000001",
                        clean(datetime(2026, 12, 7, 10, 30)),
                        clean(125.75),
                    ],
                },
                {
                    "row_number": 3,
                    "values": [
                        "000002", "", clean(250.50),
                    ],
                },
            ],
        )

    def test_invalid_protected_workbook_no_legacy_fallback(self):

        def unexpected_legacy(*args, **kwargs):

            self.fail("Protected upload reached legacy parser.")

        with patch.dict(
            self.ns,
            {"_parse_xlsx": unexpected_legacy},
        ):

            with self.assertRaises(self.error):

                self.parse_upload(
                    b"Invalid synthetic workbook"
                )

    def test_nonclient_xlsx_legacy_parser_preserved(self):

        with patch.object(
            runtime,
            "read_client_xlsx_rows_isolated",
        ) as protected_reader:

            result = self.parse_upload(
                fixture(),
                protected=False,
            )

            protected_reader.assert_not_called()

        self.assertEqual(result["row_count"], 2)

        self.assertEqual(
            result["rows"][0]["values"][0],
            "000001",
        )

    def test_csv_dispatch_unchanged(self):

        protected_result = {"synthetic": "protected CSV"}

        def protected_csv(payload, filename):

            self.assertEqual(payload, b"Reference\n000001\n")
            self.assertEqual(filename, "synthetic.csv")

            return protected_result

        def legacy_csv(payload):

            return [["Reference"], ["000001"]]

        with patch.dict(
            self.ns,
            {
                "_parse_client_csv": protected_csv,
                "_parse_csv": legacy_csv,
            },
        ), patch.object(
            runtime,
            "read_client_xlsx_rows_isolated",
        ) as protected_reader:

            actual = self.parse_upload(
                b"Reference\n000001\n",
                filename="synthetic.csv",
            )

            self.assertIs(actual, protected_result)

            legacy = self.parse_upload(
                b"Reference\n000001\n",
                protected=False,
                filename="synthetic.csv",
            )

            self.assertEqual(
                legacy["rows"][0]["values"],
                ["000001"],
            )

            protected_reader.assert_not_called()

    def test_reader_error_translation(self):

        expected = (
            "Excel workbook processing time limit exceeded."
        )

        with patch.object(
            runtime,
            "read_client_xlsx_rows_isolated",
            side_effect=runtime.ClientXlsxReaderError(
                expected
            ),
        ):

            with self.assertRaises(self.error) as raised:

                self.parse_upload(b"Synthetic workbook")

        self.assertEqual(str(raised.exception), expected)

        self.assertTrue(
            raised.exception.__suppress_context__
        )

    def test_invalid_date_rejected_before_normalization(self):

        payload = mutate_part(
            fixture(),
            "xl/worksheets/sheet1.xml",
            lambda root: set_value(root, "B2", "1e100"),
        )

        def unexpected_clean(value):

            self.fail("Rejected workbook reached normalization.")

        with patch.dict(
            self.ns,
            {"_clean_cell_value": unexpected_clean},
        ):

            with self.assertRaisesRegex(
                self.error,
                "Invalid Excel date or time serial value",
            ):

                self.parse_upload(payload)

    def test_upload_validation_precedes_reader(self):

        with patch.object(
            runtime,
            "read_client_xlsx_rows_isolated",
        ) as protected_reader:

            with self.assertRaises(self.error):

                self.parse_upload(
                    b"synthetic",
                    filename="synthetic.txt",
                )

            with self.assertRaises(self.error):

                self.parse_upload(b"")

            protected_reader.assert_not_called()

    def test_existing_normalization_limits_preserved(self):

        cases = (
            (
                [],
                "does not contain any usable rows",
                {},
            ),
            (
                [["Reference"], ["A", "B"]],
                "contains more columns than the header row",
                {},
            ),
            (
                [["Reference"], ["A"], ["B"]],
                "data rows",
                {"IMPORT_MAX_ROWS": 1},
            ),
            (
                [["A", "B"], ["C", "D"]],
                "columns",
                {"IMPORT_MAX_COLUMNS": 1},
            ),
        )

        for rows, expected, settings in cases:

            with self.subTest(expected=expected):

                with patch.dict(
                    self.ns, settings
                ), patch.object(
                    runtime,
                    "read_client_xlsx_rows_isolated",
                    return_value=rows,
                ):

                    with self.assertRaisesRegex(
                        self.error, expected
                    ):

                        self.parse_upload(
                            b"Synthetic workbook"
                        )


if __name__ == "__main__":
    unittest.main()
