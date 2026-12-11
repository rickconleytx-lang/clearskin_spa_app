"""Standalone protected Excel reader regression tests."""

import importlib
import io
import sys
import types
import unittest
import warnings
import zipfile

from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree

import openpyxl

from openpyxl.utils.datetime import (
    CALENDAR_MAC_1904,
    CALENDAR_WINDOWS_1900,
)


PACKAGE_NAME = "_psp_standalone_xlsx_reader_tests"

package = types.ModuleType(PACKAGE_NAME)

package.__path__ = [
    str(Path(__file__).resolve().parents[1] / "services")
]

sys.modules[PACKAGE_NAME] = package

reader = importlib.import_module(
    PACKAGE_NAME + ".client_xlsx_reader"
)

PREFIX = reader.PREFIX


def fixture(epoch=CALENDAR_WINDOWS_1900, iso_dates=False):

    workbook = openpyxl.Workbook(
        iso_dates=iso_dates
    )

    try:

        workbook.epoch = epoch

        sheet = workbook.active

        sheet.title = "Synthetic Clients"

        sheet.append(["Reference", "Date", "Amount"])

        sheet.append([
            "000001",
            datetime(2026, 12, 7, 10, 30),
            125.75,
        ])

        sheet["A4"] = "000002"
        sheet["C4"] = 250.50

        hidden = workbook.create_sheet("Additional Data")

        hidden.sheet_state = "hidden"

        hidden["A1"] = datetime(2026, 12, 8)

        output = io.BytesIO()
        workbook.save(output)

        return output.getvalue()

    finally:

        workbook.close()


def mutate_part(payload, part, change):

    output = io.BytesIO()

    with zipfile.ZipFile(
        io.BytesIO(payload), "r"
    ) as original:

        with zipfile.ZipFile(
            output,
            "w",
            compression=zipfile.ZIP_DEFLATED,
        ) as modified:

            for name in original.namelist():

                data = original.read(name)

                if name == part:

                    root = ElementTree.fromstring(data)

                    change(root)

                    data = ElementTree.tostring(
                        root, encoding="utf-8"
                    )

                modified.writestr(name, data)

    return output.getvalue()


def set_value(root, coordinate, value):

    matches = [
        cell for cell in root.iter(PREFIX + "c")
        if cell.get("r") == coordinate
    ]

    if len(matches) != 1:
        raise RuntimeError("Synthetic cell target unavailable.")

    node = matches[0].find(PREFIX + "v")

    if node is None:
        node = ElementTree.SubElement(
            matches[0], PREFIX + "v"
        )

    node.text = value


def expected_rows():

    return [
        ["Reference", "Date", "Amount"],
        ["000001", datetime(2026, 12, 7, 10, 30), 125.75],
        [None, None, None],
        ["000002", None, 250.50],
    ]


class ClientXlsxReaderTests(unittest.TestCase):

    def test_valid_date_formats_and_sparse_rows(self):

        for epoch in (
            CALENDAR_WINDOWS_1900,
            CALENDAR_MAC_1904,
        ):

            for iso_dates in (False, True):

                with self.subTest(
                    epoch=epoch, iso_dates=iso_dates
                ):

                    rows = reader.read_client_xlsx_rows(
                        fixture(epoch, iso_dates)
                    )

                    self.assertEqual(
                        rows, expected_rows()
                    )

    def test_out_of_range_date_serials_rejected(self):

        for value in (
            "2958466", "-10000000", "1e100"
        ):

            with self.subTest(value=value):

                payload = mutate_part(
                    fixture(),
                    "xl/worksheets/sheet1.xml",
                    lambda root: set_value(
                        root, "B2", value
                    ),
                )

                with patch.object(
                    reader,
                    "_read_validated_rows",
                ) as materialize:

                    with self.assertRaisesRegex(
                        reader.ClientXlsxReaderError,
                        "Invalid Excel date or time serial value",
                    ):

                        reader.read_client_xlsx_rows(
                            payload
                        )

                    materialize.assert_not_called()

    def test_hidden_worksheet_date_serial_rejected(self):

        payload = mutate_part(
            fixture(),
            "xl/worksheets/sheet2.xml",
            lambda root: set_value(
                root, "A1", "1e100"
            ),
        )

        with self.assertRaisesRegex(
            reader.ClientXlsxReaderError,
            "Invalid Excel date or time serial value",
        ):

            reader.read_client_xlsx_rows(payload)

    def test_large_nondate_number_preserved(self):

        payload = mutate_part(
            fixture(),
            "xl/worksheets/sheet1.xml",
            lambda root: set_value(
                root, "C2", "1e100"
            ),
        )

        rows = reader.read_client_xlsx_rows(payload)

        self.assertEqual(rows[1][2], 1e100)

    def test_invalid_optional_workbook_metadata_rejected(self):

        def change(root):

            views = root.find(PREFIX + "bookViews")

            views[0].set("windowWidth", "invalid")

        payload = mutate_part(
            fixture(),
            "xl/workbook.xml",
            change,
        )

        with patch.object(
            reader, "_read_validated_rows"
        ) as materialize:

            with self.assertRaises(
                reader.ClientXlsxReaderError
            ):

                reader.read_client_xlsx_rows(payload)

            materialize.assert_not_called()

    def test_graph_rejection_precedes_excel_loading(self):

        with patch.object(
            reader, "load_workbook"
        ) as load:

            with self.assertRaises(
                reader.ClientXlsxReaderError
            ):

                reader.read_client_xlsx_rows(
                    b"Invalid synthetic workbook"
                )

            load.assert_not_called()

    def test_reader_warning_containment(self):

        marker = "Synthetic private value"

        filters_before = list(warnings.filters)

        def emit_warning(*args, **kwargs):

            warnings.warn(marker, UserWarning)

        with patch.object(
            reader,
            "load_workbook",
            side_effect=emit_warning,
        ):

            with self.assertRaises(
                reader.ClientXlsxReaderError
            ) as raised:

                reader.read_client_xlsx_rows(
                    fixture()
                )

        self.assertNotIn(
            marker, str(raised.exception)
        )

        self.assertTrue(
            raised.exception.__suppress_context__
        )

        self.assertEqual(
            warnings.filters, filters_before
        )

    def test_reader_exception_containment(self):

        marker = "Synthetic private value"

        with patch.object(
            reader,
            "load_workbook",
            side_effect=TypeError(marker),
        ):

            with self.assertRaises(
                reader.ClientXlsxReaderError
            ) as raised:

                reader.read_client_xlsx_rows(
                    fixture()
                )

        self.assertEqual(
            str(raised.exception),
            "The Excel workbook could not be read.",
        )

        self.assertNotIn(
            marker, str(raised.exception)
        )

        self.assertTrue(
            raised.exception.__suppress_context__
        )

    def test_bounded_overstated_dimensions(self):

        def change(root):

            root.find(PREFIX + "dimension").set(
                "ref", "A1:E8"
            )

        payload = mutate_part(
            fixture(),
            "xl/worksheets/sheet1.xml",
            change,
        )

        rows = reader.read_client_xlsx_rows(payload)

        self.assertGreaterEqual(len(rows), 4)
        self.assertLessEqual(len(rows), 8)

        self.assertEqual(
            [row[:3] for row in rows[:4]],
            expected_rows(),
        )

        self.assertTrue(
            all(len(row) == 5 for row in rows)
        )

        self.assertTrue(
            all(
                value is None
                for row in rows
                for value in row[3:]
            )
        )

        self.assertTrue(
            all(
                value is None
                for row in rows[4:]
                for value in row
            )
        )

    def test_workbook_closed_on_materialization_failure(self):

        payload = fixture()

        opened = []

        original_load = reader.load_workbook

        def capture_workbook(*args, **kwargs):

            workbook = original_load(
                *args, **kwargs
            )

            original_close = workbook.close

            closed = []

            def tracked_close():

                closed.append(True)
                original_close()

            workbook.close = tracked_close

            opened.append((workbook, closed))

            return workbook

        with patch.object(
            reader,
            "load_workbook",
            side_effect=capture_workbook,
        ), patch.object(
            reader,
            "_read_validated_rows",
            side_effect=RuntimeError(
                "Synthetic extraction failure"
            ),
        ):

            with self.assertRaises(
                reader.ClientXlsxReaderError
            ):

                reader.read_client_xlsx_rows(payload)

        self.assertEqual(len(opened), 1)

        self.assertEqual(
            opened[0][1], [True]
        )

    def test_workbook_interpretation_mismatch_rejected(self):

        payload = fixture()

        validated = reader.validate_client_xlsx_graph(
            payload
        )

        validated["workbook_metadata"]["date1904"] = True

        with patch.object(
            reader,
            "validate_client_xlsx_graph",
            return_value=validated,
        ):

            with self.assertRaisesRegex(
                reader.ClientXlsxReaderError,
                "Excel reader date system mismatch",
            ):

                reader.read_client_xlsx_rows(payload)

    def test_empty_worksheet_supported(self):

        workbook = openpyxl.Workbook()

        try:

            output = io.BytesIO()
            workbook.save(output)

            rows = reader.read_client_xlsx_rows(
                output.getvalue()
            )

        finally:

            workbook.close()

        self.assertTrue(
            all(
                value is None
                for row in rows
                for value in row
            )
        )


if __name__ == "__main__":
    unittest.main()
