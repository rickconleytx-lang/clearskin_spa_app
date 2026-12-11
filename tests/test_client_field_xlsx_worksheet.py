"""Permanent standalone worksheet structure regression tests."""

import importlib
import sys
import types
import unittest

from pathlib import Path
from unittest.mock import patch


package_name = "_psp_standalone_worksheet_tests"

package = types.ModuleType(package_name)

package.__path__ = [
    str(Path(__file__).resolve().parents[1] / "services")
]

sys.modules[package_name] = package

try:

    guard = importlib.import_module(
        package_name + ".client_xlsx_worksheet"
    )

finally:

    for name in tuple(sys.modules):

        if name == package_name or name.startswith(package_name + "."):
            del sys.modules[name]


def document(body):

    return (
        f'<worksheet xmlns="{guard.SHEET_NS}">'
        + body
        + '</worksheet>'
    ).encode("utf-8")


def fixture():

    return (
        '<dimension ref="A1:C2"/>'
        '<sheetData>'
        '<row r="1">'
        '<c r="A1" t="inlineStr"><is><t>Reference</t></is></c>'
        '<c r="B1" t="inlineStr"><is><t>Name</t></is></c>'
        '<c r="C1" t="inlineStr"><is><t>Amount</t></is></c>'
        '</row>'
        '<row r="2">'
        '<c r="A2" t="inlineStr"><is><t>000001</t></is></c>'
        '<c r="B2" t="inlineStr"><is><t>Synthetic Client</t></is></c>'
        '<c r="C2"><v>125.75</v></c>'
        '</row>'
        '</sheetData>'
    )


class ClientXlsxWorksheetTests(unittest.TestCase):

    def validate(self, body):

        return guard.validate_client_xlsx_worksheet(
            document(body)
        )

    def reject(self, body, expected):

        with self.assertRaises(
            guard.ClientXlsxWorksheetError
        ) as raised:

            self.validate(body)

        self.assertEqual(str(raised.exception), expected)

    def test_valid_worksheet_inventory(self):

        result = self.validate(fixture())

        self.assertEqual(result["declared_bounds"], (1, 1, 3, 2))
        self.assertEqual(result["actual_cell_bounds"], (1, 1, 3, 2))
        self.assertEqual(result["row_count"], 2)
        self.assertEqual(result["cell_count"], 6)
        self.assertEqual(result["first_row"], 1)
        self.assertEqual(result["max_row"], 2)
        self.assertEqual(result["max_column"], 3)
        self.assertEqual(result["implicit_row_count"], 0)
        self.assertEqual(result["implicit_cell_count"], 0)

        for value in ("Synthetic Client", "000001", "125.75"):
            self.assertNotIn(value, repr(result))

    def test_implicit_coordinates(self):

        result = self.validate(
            '<sheetData>'
            '<row><c/><c/></row>'
            '<row><c r="B2"/><c/></row>'
            '</sheetData>'
        )

        self.assertEqual(result["row_count"], 2)
        self.assertEqual(result["cell_count"], 4)
        self.assertEqual(result["implicit_row_count"], 2)
        self.assertEqual(result["implicit_cell_count"], 3)
        self.assertEqual(result["actual_cell_bounds"], (1, 1, 3, 2))

    def test_sparse_worksheet(self):

        result = self.validate(
            '<sheetData>'
            '<row r="3"><c r="B3"/><c r="F3"/></row>'
            '<row r="7"><c r="D7"/></row>'
            '<row r="8"/>'
            '</sheetData>'
        )

        self.assertEqual(result["first_row"], 3)
        self.assertEqual(result["max_row"], 8)
        self.assertEqual(result["max_column"], 6)
        self.assertEqual(result["row_count"], 3)
        self.assertEqual(result["cell_count"], 3)
        self.assertEqual(result["actual_cell_bounds"], (2, 3, 6, 7))

    def test_empty_and_missing_dimensions(self):

        result = self.validate('<sheetData/>')

        self.assertEqual(result["row_count"], 0)
        self.assertEqual(result["cell_count"], 0)
        self.assertIsNone(result["declared_bounds"])
        self.assertIsNone(result["actual_cell_bounds"])

        result = self.validate(
            '<dimension ref="A1"/><sheetData/>'
        )

        self.assertEqual(result["declared_bounds"], (1, 1, 1, 1))

        result = self.validate('<sheetData><row/></sheetData>')

        self.assertEqual(result["max_row"], 1)
        self.assertEqual(result["cell_count"], 0)

    def test_invalid_row_syntax(self):

        for value in (
            "0", "-1", "+1", "01", "1.0", "1.5", "", "abc"
        ):

            with self.subTest(value=value):

                self.reject(
                    f'<sheetData><row r="{value}"/></sheetData>',
                    "Invalid Excel worksheet row index.",
                )

    def test_duplicate_and_out_of_order_rows(self):

        for second in ("1", "2"):

            with self.subTest(second=second):

                self.reject(
                    '<sheetData><row r="2"/>'
                    f'<row r="{second}"/></sheetData>',
                    "Excel worksheet rows are not strictly increasing.",
                )

    def test_invalid_cell_coordinate_syntax(self):

        for value in (
            "A0", "A01", "a1", "$A$1", "A-1",
            "1", "A", "", "A1:B2", "A1.0",
        ):

            with self.subTest(value=value):

                self.reject(
                    '<sheetData><row r="1">'
                    f'<c r="{value}"/></row></sheetData>',
                    "Invalid Excel worksheet cell coordinate.",
                )

    def test_duplicate_and_out_of_order_cells(self):

        for second in ("B1", "A1"):

            with self.subTest(second=second):

                self.reject(
                    '<sheetData><row r="1"><c r="B1"/>'
                    f'<c r="{second}"/></row></sheetData>',
                    "Excel worksheet cells are not strictly increasing.",
                )

    def test_cell_parent_row_consistency(self):

        self.reject(
            '<sheetData><row r="2"><c r="A3"/></row></sheetData>',
            "Excel worksheet cell coordinate disagrees with row.",
        )

    def test_excel_coordinate_boundaries(self):

        with patch.multiple(
            guard,
            CLIENT_WORKSHEET_MAX_ROWS=guard.EXCEL_MAX_ROWS,
            CLIENT_WORKSHEET_MAX_COLUMNS=guard.EXCEL_MAX_COLUMNS,
            CLIENT_WORKSHEET_MAX_CELLS=(
                guard.EXCEL_MAX_ROWS * guard.EXCEL_MAX_COLUMNS
            ),
        ):

            result = self.validate(
                '<sheetData><row r="1048576">'
                '<c r="XFD1048576"/></row></sheetData>'
            )

        self.assertEqual(result["max_row"], 1048576)
        self.assertEqual(result["max_column"], 16384)

        self.reject(
            '<sheetData><row r="1048577"/></sheetData>',
            "Excel worksheet row index outside supported range.",
        )

        self.reject(
            '<sheetData><row r="1"><c r="XFE1"/></row></sheetData>',
            "Excel worksheet cell coordinate outside supported range.",
        )

        self.reject(
            '<sheetData><row r="1048576"/><row/></sheetData>',
            "Excel worksheet row index outside supported range.",
        )

        self.reject(
            '<sheetData><row r="1"><c r="XFD1"/><c/>'
            '</row></sheetData>',
            "Excel worksheet cell coordinate outside supported range.",
        )

    def test_dimension_syntax_and_placement(self):

        for value in (
            "A0", "A:A", "1:2", "B2:A1", "XFE1",
            "A1:B2:C3", "$A$1", "",
        ):

            with self.subTest(value=value):

                self.reject(
                    f'<dimension ref="{value}"/><sheetData/>',
                    "Invalid Excel worksheet dimension.",
                )

        for body in (
            '<dimension ref="A1"/><dimension ref="A1"/><sheetData/>',
            '<sheetData/><dimension ref="A1"/>',
        ):

            with self.subTest(body=body):

                self.reject(
                    body,
                    "Invalid Excel worksheet dimension placement.",
                )

    def test_document_root_and_data_collection(self):

        with self.assertRaises(
            guard.ClientXlsxWorksheetError
        ) as raised:

            guard.validate_client_xlsx_worksheet(
                b"<unexpected/>"
            )

        self.assertEqual(
            str(raised.exception),
            "Invalid Excel worksheet document root.",
        )

        self.reject(
            '<dimension ref="A1"/>',
            "Excel worksheet data collection missing.",
        )

        self.reject(
            '<sheetData/><sheetData/>',
            "Duplicate Excel worksheet data collection.",
        )

        self.reject(
            '<sheetData invalid="1"/>',
            "Invalid Excel worksheet data structure.",
        )

    def test_misplaced_structural_elements(self):

        for body in (
            '<sheetData/><other><row r="1"/></other>',
            '<sheetData/><other><c r="A1"/></other>',
            '<other><dimension ref="A1"/></other><sheetData/>',
            '<other><sheetData/></other>',
        ):

            with self.subTest(body=body):

                self.reject(
                    body,
                    "Misplaced Excel worksheet structural element.",
                )

        self.reject(
            '<sheetData><unexpected/></sheetData>',
            "Invalid Excel worksheet row structure.",
        )

        self.reject(
            '<sheetData><row><unexpected/></row></sheetData>',
            "Invalid Excel worksheet cell structure.",
        )

    def test_cell_content_structure(self):

        self.reject(
            '<sheetData><row><c><v>1</v><v>2</v></c>'
            '</row></sheetData>',
            "Invalid Excel worksheet cell content structure.",
        )

        self.reject(
            '<sheetData><row><c><unexpected/></c></row></sheetData>',
            "Invalid Excel worksheet cell content structure.",
        )

        self.reject(
            '<sheetData/><other><v>1</v></other>',
            "Misplaced Excel worksheet cell content.",
        )

        self.reject(
            '<sheetData><row><c><v><nested/></v></c>'
            '</row></sheetData>',
            "Invalid Excel worksheet element structure.",
        )

        self.reject(
            '<sheetData><row>unexpected<c/></row></sheetData>',
            "Invalid Excel worksheet text structure.",
        )

        result = self.validate(
            '<sheetData><row><c><f>1+1</f><v>2</v></c>'
            '<c t="inlineStr"><is><r><t>Text</t></r></is></c>'
            '</row></sheetData>'
        )

        self.assertEqual(result["cell_count"], 2)

    def test_xml_preflight_precedes_worksheet_scan(self):

        payload = b"<!DOCTYPE worksheet>" + document(fixture())

        with patch.object(
            guard, "_scan_worksheet"
        ) as scanner:

            with self.assertRaises(
                guard.ClientXlsxWorksheetError
            ) as raised:

                guard.validate_client_xlsx_worksheet(payload)

            self.assertEqual(
                str(raised.exception),
                "Excel XML document type prohibited.",
            )

            scanner.assert_not_called()

        with patch.object(
            guard, "_scan_worksheet"
        ) as scanner:

            with self.assertRaises(
                guard.ClientXlsxWorksheetError
            ):

                guard.validate_client_xlsx_worksheet(
                    b"<worksheet>"
                )

            scanner.assert_not_called()

    def test_document_byte_limits_and_types(self):

        payload = document(fixture())

        with patch.object(
            guard, "CLIENT_WORKSHEET_MAX_BYTES", len(payload)
        ):

            guard.validate_client_xlsx_worksheet(payload)

        with patch.object(
            guard, "CLIENT_WORKSHEET_MAX_BYTES", len(payload) - 1
        ), patch.object(
            guard, "validate_client_xml_document"
        ) as validator:

            self.reject(
                fixture(),
                "Excel worksheet document size limit exceeded.",
            )

            validator.assert_not_called()

        for value in (None, "", b"", bytearray(payload)):

            with self.subTest(value_type=type(value).__name__):

                with self.assertRaises(
                    guard.ClientXlsxWorksheetError
                ) as raised:

                    guard.validate_client_xlsx_worksheet(value)

                self.assertEqual(
                    str(raised.exception),
                    "Invalid Excel worksheet document.",
                )


    def test_declared_dimensions_cover_actual_cells(self):

        for bounds in (
            "A1:B2",
            "A1:C1",
            "B1:C2",
            "A2:C2",
        ):

            with self.subTest(bounds=bounds):

                body = fixture().replace(
                    'ref="A1:C2"',
                    f'ref="{bounds}"',
                )

                self.reject(
                    body,
                    "Excel worksheet dimensions do not cover actual cells.",
                )

    def test_bounded_overstated_dimensions(self):

        body = fixture().replace(
            'ref="A1:C2"',
            'ref="A1:F8"',
        )

        result = self.validate(body)

        self.assertEqual(result["cell_count"], 6)
        self.assertEqual(result["materialization_rows"], 8)
        self.assertEqual(result["materialization_columns"], 6)
        self.assertEqual(result["materialization_cells"], 48)

    def test_declared_dimension_resource_limits(self):

        self.reject(
            '<dimension ref="A1:A100001"/><sheetData/>',
            "Excel worksheet row limit exceeded.",
        )

        self.reject(
            '<dimension ref="A1:GS1"/><sheetData/>',
            "Excel worksheet column limit exceeded.",
        )

        result = self.validate(
            '<dimension ref="A1:GR5000"/><sheetData/>'
        )

        self.assertEqual(
            result["materialization_cells"], 1_000_000
        )

        self.reject(
            '<dimension ref="A1:GR5001"/><sheetData/>',
            "Excel worksheet materialization limit exceeded.",
        )

    def test_actual_coordinate_resource_limits(self):

        self.reject(
            '<sheetData><row r="100001"/></sheetData>',
            "Excel worksheet row limit exceeded.",
        )

        self.reject(
            '<sheetData><row r="1"><c r="GS1"/></row></sheetData>',
            "Excel worksheet column limit exceeded.",
        )

        result = self.validate(
            '<sheetData><row r="100000"/></sheetData>'
        )

        self.assertEqual(
            result["materialization_rows"], 100_000
        )

        self.assertEqual(
            result["materialization_cells"], 100_000
        )

        result = self.validate(
            '<sheetData><row r="1"><c r="GR1"/></row></sheetData>'
        )

        self.assertEqual(
            result["materialization_columns"], 200
        )

    def test_materialization_budget_boundary(self):

        body = (
            '<sheetData>'
            '<row r="4"><c r="C4"/></row>'
            '</sheetData>'
        )

        with patch.object(
            guard, "CLIENT_WORKSHEET_MAX_CELLS", 12
        ):

            result = self.validate(body)

            self.assertEqual(result["cell_count"], 1)
            self.assertEqual(result["materialization_cells"], 12)

        with patch.object(
            guard, "CLIENT_WORKSHEET_MAX_CELLS", 11
        ):

            self.reject(
                body,
                "Excel worksheet materialization limit exceeded.",
            )

    def test_sparse_and_offset_materialization(self):

        result = self.validate(
            '<dimension ref="B2:C4"/>'
            '<sheetData>'
            '<row r="2"><c r="B2"/></row>'
            '<row r="4"><c r="C4"/></row>'
            '</sheetData>'
        )

        self.assertEqual(
            result["actual_cell_bounds"], (2, 2, 3, 4)
        )

        self.assertEqual(result["cell_count"], 2)
        self.assertEqual(result["materialization_rows"], 4)
        self.assertEqual(result["materialization_columns"], 3)
        self.assertEqual(result["materialization_cells"], 12)

        self.reject(
            '<sheetData><row r="5001"><c r="GR5001"/></row>'
            '</sheetData>',
            "Excel worksheet materialization limit exceeded.",
        )

    def test_empty_worksheet_materialization(self):

        result = self.validate('<sheetData/>')

        self.assertEqual(result["materialization_rows"], 0)
        self.assertEqual(result["materialization_columns"], 0)
        self.assertEqual(result["materialization_cells"], 0)

        result = self.validate(
            '<dimension ref="A1"/><sheetData/>'
        )

        self.assertEqual(result["cell_count"], 0)
        self.assertEqual(result["materialization_cells"], 1)

        result = self.validate(
            '<sheetData><row r="8"/></sheetData>'
        )

        self.assertEqual(result["materialization_rows"], 8)
        self.assertEqual(result["materialization_columns"], 1)
        self.assertEqual(result["materialization_cells"], 8)

    def test_explicit_blank_rows_accounted_for(self):

        result = self.validate(
            '<dimension ref="A1:B2"/>'
            '<sheetData>'
            '<row r="1"><c r="A1"/><c r="B1"/></row>'
            '<row r="2"><c r="A2"/></row>'
            '<row r="8"/>'
            '</sheetData>'
        )

        self.assertEqual(result["actual_cell_bounds"], (1, 1, 2, 2))
        self.assertEqual(result["row_count"], 3)
        self.assertEqual(result["materialization_rows"], 8)
        self.assertEqual(result["materialization_columns"], 2)
        self.assertEqual(result["materialization_cells"], 16)

        with patch.object(
            guard, "CLIENT_WORKSHEET_MAX_ROWS", 7
        ):

            self.reject(
                '<dimension ref="A1"/>'
                '<sheetData>'
                '<row r="1"><c r="A1"/></row>'
                '<row r="8"/>'
                '</sheetData>',
                "Excel worksheet row limit exceeded.",
            )


    def test_valid_shared_string_references(self):

        payload = document(
            '<sheetData><row>'
            '<c t="s"><v>0</v></c>'
            '<c t="s"><v>1</v></c>'
            '<c t="s"><v>2</v></c>'
            '</row></sheetData>'
        )

        result = guard.validate_client_xlsx_worksheet(
            payload,
            shared_string_lengths=(9, 6, 0),
        )

        self.assertEqual(result["shared_string_references"], 3)
        self.assertEqual(result["shared_string_characters"], 15)
        self.assertEqual(result["max_shared_string_index"], 2)

    def test_missing_and_out_of_range_shared_strings(self):

        payload = document(
            '<sheetData><row>'
            '<c t="s"><v>0</v></c>'
            '</row></sheetData>'
        )

        with self.assertRaisesRegex(
            guard.ClientXlsxWorksheetError,
            "Invalid Excel worksheet shared-string reference",
        ):

            guard.validate_client_xlsx_worksheet(payload)

        payload = document(
            '<sheetData><row>'
            '<c t="s"><v>2</v></c>'
            '</row></sheetData>'
        )

        with self.assertRaisesRegex(
            guard.ClientXlsxWorksheetError,
            "Invalid Excel worksheet shared-string reference",
        ):

            guard.validate_client_xlsx_worksheet(
                payload,
                shared_string_lengths=(3, 6),
            )

    def test_invalid_shared_string_reference_syntax(self):

        for value in (
            "-1", "+1", "01", "1.0", "1.5",
            " 1", "1 ", "invalid", "99999999999",
        ):

            with self.subTest(value=value):

                payload = document(
                    '<sheetData><row><c t="s">'
                    f'<v>{value}</v>'
                    '</c></row></sheetData>'
                )

                with self.assertRaisesRegex(
                    guard.ClientXlsxWorksheetError,
                    "Invalid Excel worksheet shared-string reference",
                ):

                    guard.validate_client_xlsx_worksheet(
                        payload,
                        shared_string_lengths=(3, 6),
                    )

    def test_missing_shared_string_value(self):

        for cell in (
            '<c t="s"/>',
            '<c t="s"><v/></c>',
            '<c t="s"><v> </v></c>',
        ):

            with self.subTest(cell=cell):

                payload = document(
                    '<sheetData><row>'
                    + cell
                    + '</row></sheetData>'
                )

                with self.assertRaisesRegex(
                    guard.ClientXlsxWorksheetError,
                    "Invalid Excel worksheet shared-string reference",
                ):

                    guard.validate_client_xlsx_worksheet(
                        payload,
                        shared_string_lengths=(6,),
                    )

    def test_valid_cell_style_references(self):

        payload = document(
            '<sheetData><row>'
            '<c/>'
            '<c s="0"/>'
            '<c s="1"><v>123</v></c>'
            '<c s="2"><v>125.75</v></c>'
            '</row></sheetData>'
        )

        result = guard.validate_client_xlsx_worksheet(
            payload,
            cell_style_count=3,
        )

        self.assertEqual(result["style_reference_count"], 3)
        self.assertEqual(result["max_style_index"], 2)

        result = self.validate(
            '<sheetData><row><c/></row></sheetData>'
        )

        self.assertEqual(result["style_reference_count"], 0)
        self.assertEqual(result["max_style_index"], 0)

    def test_invalid_cell_style_references(self):

        for value in (
            "-1", "1", "+0", "00", "0.0",
            "", "invalid", "99999999999",
        ):

            with self.subTest(value=value):

                self.reject(
                    '<sheetData><row>'
                    f'<c s="{value}"/>'
                    '</row></sheetData>',
                    "Invalid Excel worksheet cell style reference.",
                )

        payload = document(
            '<sheetData><row><c s="3"/></row></sheetData>'
        )

        with self.assertRaisesRegex(
            guard.ClientXlsxWorksheetError,
            "Invalid Excel worksheet cell style reference",
        ):

            guard.validate_client_xlsx_worksheet(
                payload,
                cell_style_count=3,
            )

    def test_invalid_reference_resource_inventories(self):

        payload = document('<sheetData/>')

        for lengths in (
            None, [], ("6",), (-1,), (True,), (32768,),
        ):

            with self.subTest(lengths=lengths):

                with self.assertRaisesRegex(
                    guard.ClientXlsxWorksheetError,
                    "Invalid Excel shared-string resource inventory",
                ):

                    guard.validate_client_xlsx_worksheet(
                        payload,
                        shared_string_lengths=lengths,
                    )

        for count in (None, True, 0, -1, 1025, "2"):

            with self.subTest(count=count):

                with self.assertRaisesRegex(
                    guard.ClientXlsxWorksheetError,
                    "Invalid Excel cell style resource inventory",
                ):

                    guard.validate_client_xlsx_worksheet(
                        payload,
                        cell_style_count=count,
                    )

        with patch.object(
            guard, "CLIENT_WORKSHEET_MAX_SHARED_STRINGS", 1
        ):

            with self.assertRaisesRegex(
                guard.ClientXlsxWorksheetError,
                "Invalid Excel shared-string resource inventory",
            ):

                guard.validate_client_xlsx_worksheet(
                    payload,
                    shared_string_lengths=(1, 1),
                )

        with patch.object(
            guard, "CLIENT_WORKSHEET_MAX_SHARED_TABLE_CHARS", 10
        ):

            with self.assertRaisesRegex(
                guard.ClientXlsxWorksheetError,
                "Invalid Excel shared-string resource inventory",
            ):

                guard.validate_client_xlsx_worksheet(
                    payload,
                    shared_string_lengths=(6, 5),
                )

    def test_repeated_shared_string_character_accounting(self):

        payload = document(
            '<sheetData>'
            '<row><c t="s"><v>0</v></c></row>'
            '<row><c t="s"><v>0</v></c></row>'
            '<row><c t="s"><v>1</v></c></row>'
            '<row><c t="s"><v>&#48;</v></c></row>'
            '</sheetData>'
        )

        result = guard.validate_client_xlsx_worksheet(
            payload,
            shared_string_lengths=(32767, 6),
        )

        self.assertEqual(result["shared_string_references"], 4)

        self.assertEqual(
            result["shared_string_characters"],
            3 * 32767 + 6,
        )

        self.assertEqual(result["max_shared_string_index"], 1)

        empty = self.validate('<sheetData/>')

        self.assertEqual(empty["shared_string_references"], 0)
        self.assertEqual(empty["shared_string_characters"], 0)
        self.assertIsNone(empty["max_shared_string_index"])
        self.assertIsNone(empty["max_style_index"])


    def test_valid_scalar_cell_types(self):

        result = self.validate(
            '<sheetData><row>'
            '<c><v>125.75</v></c>'
            '<c t="b"><v>1</v></c>'
            '<c t="str"><v>000001</v></c>'
            '<c t="e"><v>#N/A</v></c>'
            '<c/>'
            '</row></sheetData>'
        )

        self.assertEqual(result["cell_count"], 5)
        self.assertEqual(result["scalar_text_characters"], 17)
        self.assertEqual(result["expanded_text_characters"], 17)
        self.assertEqual(result["formula_count"], 0)

        self.assertNotIn("000001", repr(result))
        self.assertNotIn("125.75", repr(result))

    def test_numeric_value_syntax_and_limits(self):

        for value in (
            "0", "-125", "+125", "125.75",
            "1E-10", "-2.5e+12", ".5", "1.",
        ):

            with self.subTest(value=value):

                self.validate(
                    '<sheetData><row><c>'
                    f'<v>{value}</v>'
                    '</c></row></sheetData>'
                )

        for value in (
            "NaN", "INF", "Infinity", "1e9999",
            "1,000", "1_000", " 5", "5 ",
            "invalid", "9" * 129,
        ):

            with self.subTest(value=value):

                self.reject(
                    '<sheetData><row><c>'
                    f'<v>{value}</v>'
                    '</c></row></sheetData>',
                    "Invalid Excel numeric cell value.",
                )

    def test_boolean_cell_values(self):

        for value in ("0", "1"):

            self.validate(
                '<sheetData><row><c t="b">'
                f'<v>{value}</v>'
                '</c></row></sheetData>'
            )

        for value in ("2", "-1", "true", "false", "1.0"):

            with self.subTest(value=value):

                self.reject(
                    '<sheetData><row><c t="b">'
                    f'<v>{value}</v>'
                    '</c></row></sheetData>',
                    "Invalid Excel Boolean cell value.",
                )

    def test_iso_date_and_time_values(self):

        for value in (
            "2026-12-07",
            "2024-02-29",
            "2026-12-07T10:30:00",
            "2026-12-07T10:30:00.125",
            "10:30:00",
        ):

            with self.subTest(value=value):

                self.validate(
                    '<sheetData><row><c t="d">'
                    f'<v>{value}</v>'
                    '</c></row></sheetData>'
                )

        for value in (
            "2026-02-29", "2026-13-01",
            "2026-12-07T25:00:00",
            "10:70:00", "invalid",
            "2026-12-07extra",
        ):

            with self.subTest(value=value):

                self.reject(
                    '<sheetData><row><c t="d">'
                    f'<v>{value}</v>'
                    '</c></row></sheetData>',
                    "Invalid Excel ISO date or time value.",
                )

    def test_excel_error_value_policy(self):

        for value in ("#N/A", "#DIV/0!", "#VALUE!", "#REF!"):

            self.validate(
                '<sheetData><row><c t="e">'
                f'<v>{value}</v>'
                '</c></row></sheetData>'
            )

        self.reject(
            '<sheetData><row><c t="e"><v>unknown</v></c>'
            '</row></sheetData>',
            "Invalid Excel error cell value.",
        )

    def test_inline_plain_and_rich_text_accounting(self):

        result = self.validate(
            '<sheetData><row>'
            '<c t="inlineStr"><is>'
            '<t xml:space="preserve"> Text </t>'
            '</is></c>'
            '<c t="inlineStr"><is>'
            '<r><rPr><b/></rPr><t>Hello</t></r>'
            '<r><t>World</t></r>'
            '</is></c>'
            '<c t="inlineStr"/>'
            '</row></sheetData>'
        )

        self.assertEqual(result["inline_string_characters"], 16)
        self.assertEqual(result["expanded_text_characters"], 16)

        self.assertNotIn("Hello", repr(result))

    def test_invalid_inline_string_structures(self):

        for content in (
            '<t>A</t><t>B</t>',
            '<t>A</t><r><t>B</t></r>',
            '<r><unexpected/></r>',
            '<r><t>A</t><t>B</t></r>',
            '<t xml:space="invalid">Text</t>',
            '<rPh><t>Text</t></rPh>',
        ):

            with self.subTest(content=content):

                self.reject(
                    '<sheetData><row><c t="inlineStr"><is>'
                    + content
                    + '</is></c></row></sheetData>',
                    "Invalid Excel inline-string structure.",
                )

        self.reject(
            '<sheetData><row><c t="inlineStr"><is>'
            '<r><rPr><b/><b/></rPr><t>Text</t></r>'
            '</is></c></row></sheetData>',
            "Invalid Excel inline-string formatting.",
        )

    def test_cell_type_and_content_consistency(self):

        self.reject(
            '<sheetData><row><c t="unknown"/></row></sheetData>',
            "Unsupported Excel worksheet cell type.",
        )

        for cell in (
            '<c><is><t>Text</t></is></c>',
            '<c t="inlineStr"><v>1</v></c>',
            '<c t="inlineStr"><f>1+1</f></c>',
        ):

            with self.subTest(cell=cell):

                self.reject(
                    '<sheetData><row>' + cell
                    + '</row></sheetData>',
                    "Conflicting Excel worksheet cell content.",
                )

        self.reject(
            '<sheetData><row><c><v unexpected="1">1</v></c>'
            '</row></sheetData>',
            "Invalid Excel worksheet value structure.",
        )

    def test_cached_and_uncached_formula_metadata(self):

        result = self.validate(
            '<sheetData><row>'
            '<c><f>1+1</f><v>2</v></c>'
            '<c><f>2+2</f><v/></c>'
            '<c t="str"><f>1+1</f><v>Text</v></c>'
            '</row></sheetData>'
        )

        self.assertEqual(result["formula_count"], 3)
        self.assertEqual(result["formula_characters"], 9)
        self.assertEqual(result["scalar_text_characters"], 5)

        self.reject(
            '<sheetData><row><c>'
            '<v>2</v><f>1+1</f>'
            '</c></row></sheetData>',
            "Invalid Excel cell formula placement.",
        )

        self.reject(
            '<sheetData><row><c>'
            '<f t="unexpected">1+1</f>'
            '</c></row></sheetData>',
            "Unsupported Excel cell formula type.",
        )

        with patch.object(
            guard, "CLIENT_CELL_MAX_FORMULA_CHARS", 2
        ):

            self.reject(
                '<sheetData><row><c><f>1+1</f></c>'
                '</row></sheetData>',
                "Excel cell formula length limit exceeded.",
            )

    def test_bounded_cell_subtree_resources(self):

        body = (
            '<sheetData><row><c t="inlineStr">'
            '<is><t>Text</t></is>'
            '</c></row></sheetData>'
        )

        with patch.object(
            guard, "CLIENT_CELL_MAX_ELEMENTS", 2
        ):

            self.reject(
                body,
                "Excel cell element limit exceeded.",
            )

        with patch.object(
            guard, "CLIENT_CELL_MAX_TOTAL_CHARS", 3
        ):

            self.reject(
                body,
                "Excel cell character budget exceeded.",
            )

        with patch.object(
            guard, "CLIENT_CELL_MAX_ATTRIBUTE_CHARS", 4
        ):

            self.reject(
                body,
                "Excel cell attribute limit exceeded.",
            )

        with patch.object(
            guard, "CLIENT_CELL_MAX_TOTAL_ATTRIBUTE_CHARS", 4
        ):

            self.reject(
                body,
                "Excel cell attribute limit exceeded.",
            )

    def test_text_and_rich_run_resource_limits(self):

        body = (
            '<sheetData><row>'
            '<c t="str"><v>Text</v></c>'
            '</row></sheetData>'
        )

        with patch.object(
            guard, "CLIENT_CELL_MAX_TEXT_CHARS", 4
        ):

            self.validate(body)

        with patch.object(
            guard, "CLIENT_CELL_MAX_TEXT_CHARS", 3
        ):

            self.reject(
                body,
                "Excel cell text limit exceeded.",
            )

            self.reject(
                '<sheetData><row><c t="inlineStr"><is>'
                '<r><t>AB</t></r><r><t>CD</t></r>'
                '</is></c></row></sheetData>',
                "Excel cell text limit exceeded.",
            )

        with patch.object(
            guard, "CLIENT_CELL_MAX_RICH_TEXT_RUNS", 1
        ):

            self.reject(
                '<sheetData><row><c t="inlineStr"><is>'
                '<r><t>A</t></r><r><t>B</t></r>'
                '</is></c></row></sheetData>',
                "Excel inline-string run limit exceeded.",
            )

    def test_combined_character_accounting_across_chunks(self):

        body = (
            '<sheetData><row>'
            '<c t="s"><v>0</v></c>'
            '<c t="inlineStr"><is><t>A&amp;B</t></is></c>'
            '<c t="str"><v>0001</v></c>'
            '<c><f>1+1</f><v>2</v></c>'
            '</row></sheetData>'
        )

        payload = document(body).decode("utf-8").encode("utf-16")

        with patch.object(
            guard, "CLIENT_WORKSHEET_READ_CHUNK", 7
        ):

            result = guard.validate_client_xlsx_worksheet(
                payload,
                shared_string_lengths=(10,),
            )

        self.assertEqual(result["shared_string_characters"], 10)
        self.assertEqual(result["inline_string_characters"], 3)
        self.assertEqual(result["scalar_text_characters"], 5)
        self.assertEqual(result["expanded_text_characters"], 18)
        self.assertEqual(result["formula_count"], 1)
        self.assertEqual(result["formula_characters"], 3)


    def test_worksheet_expanded_text_budget(self):

        payload = document(
            '<sheetData><row>'
            '<c t="s"><v>0</v></c>'
            '<c t="inlineStr"><is><t>ABC</t></is></c>'
            '<c t="str"><v>12</v></c>'
            '</row></sheetData>'
        )

        with patch.object(
            guard, "CLIENT_WORKSHEET_MAX_EXPANDED_CHARS", 10
        ):

            result = guard.validate_client_xlsx_worksheet(
                payload,
                shared_string_lengths=(5,),
            )

            self.assertEqual(
                result["expanded_text_characters"], 10
            )

        with patch.object(
            guard, "CLIENT_WORKSHEET_MAX_EXPANDED_CHARS", 9
        ):

            with self.assertRaisesRegex(
                guard.ClientXlsxWorksheetError,
                "Excel worksheet expanded text budget exceeded",
            ):

                guard.validate_client_xlsx_worksheet(
                    payload,
                    shared_string_lengths=(5,),
                )

    def test_repeated_shared_text_budget(self):

        payload = document(
            '<sheetData><row>'
            '<c t="s"><v>0</v></c>'
            '<c t="s"><v>0</v></c>'
            '<c t="s"><v>0</v></c>'
            '</row></sheetData>'
        )

        with patch.object(
            guard, "CLIENT_WORKSHEET_MAX_EXPANDED_CHARS", 12
        ):

            result = guard.validate_client_xlsx_worksheet(
                payload,
                shared_string_lengths=(4,),
            )

            self.assertEqual(
                result["expanded_text_characters"], 12
            )

        with patch.object(
            guard, "CLIENT_WORKSHEET_MAX_EXPANDED_CHARS", 11
        ):

            with self.assertRaisesRegex(
                guard.ClientXlsxWorksheetError,
                "Excel worksheet expanded text budget exceeded",
            ):

                guard.validate_client_xlsx_worksheet(
                    payload,
                    shared_string_lengths=(4,),
                )

    def test_worksheet_formula_character_budget(self):

        body = (
            '<sheetData><row>'
            '<c><f>1+1</f><v>2</v></c>'
            '<c><f>2+2</f><v>4</v></c>'
            '</row></sheetData>'
        )

        with patch.object(
            guard, "CLIENT_WORKSHEET_MAX_FORMULA_CHARS", 6
        ):

            result = self.validate(body)

            self.assertEqual(result["formula_count"], 2)
            self.assertEqual(result["formula_characters"], 6)

        with patch.object(
            guard, "CLIENT_WORKSHEET_MAX_FORMULA_CHARS", 5
        ):

            self.reject(
                body,
                "Excel worksheet formula character budget exceeded.",
            )

    def test_workbook_combined_worksheet_inventory(self):

        budget = guard.ClientXlsxWorksheetBudget()

        first = self.validate(
            '<sheetData><row><c t="str"><v>ABC</v></c>'
            '<c><v>1</v></c></row></sheetData>'
        )

        second = self.validate(
            '<sheetData><row r="2">'
            '<c r="B2"><f>1+1</f><v>2</v></c>'
            '</row></sheetData>'
        )

        budget.add(first)
        budget.add(second)

        result = budget.snapshot()

        self.assertEqual(result["worksheet_count"], 2)
        self.assertEqual(result["materialization_rows"], 3)
        self.assertEqual(result["materialization_cells"], 6)
        self.assertEqual(result["cell_count"], 3)
        self.assertEqual(result["expanded_text_characters"], 5)
        self.assertEqual(result["formula_count"], 1)
        self.assertEqual(result["formula_characters"], 3)
        self.assertEqual(result["shared_string_references"], 0)

        result["worksheet_count"] = 999

        self.assertEqual(
            budget.snapshot()["worksheet_count"], 2
        )

    def test_workbook_worksheet_count_budget(self):

        inventory = self.validate('<sheetData/>')

        budget = guard.ClientXlsxWorksheetBudget()

        with patch.object(
            guard, "CLIENT_WORKBOOK_MAX_WORKSHEETS", 2
        ):

            budget.add(inventory)
            budget.add(inventory)

            before = budget.snapshot()

            with self.assertRaisesRegex(
                guard.ClientXlsxWorksheetError,
                "Excel workbook worksheet budget exceeded",
            ):

                budget.add(inventory)

            self.assertEqual(budget.snapshot(), before)

    def test_workbook_row_and_materialization_budgets(self):

        inventory = self.validate(
            '<sheetData><row r="2"><c r="B2"/>'
            '</row></sheetData>'
        )

        for limit_name, limit, error in (
            (
                "CLIENT_WORKBOOK_MAX_MATERIALIZATION_ROWS",
                4,
                "Excel workbook row budget exceeded",
            ),
            (
                "CLIENT_WORKBOOK_MAX_MATERIALIZATION_CELLS",
                8,
                "Excel workbook materialization budget exceeded",
            ),
        ):

            with self.subTest(limit_name=limit_name):

                budget = guard.ClientXlsxWorksheetBudget()

                with patch.object(guard, limit_name, limit):

                    budget.add(inventory)
                    budget.add(inventory)

                    before = budget.snapshot()

                    with self.assertRaisesRegex(
                        guard.ClientXlsxWorksheetError,
                        error,
                    ):

                        budget.add(inventory)

                    self.assertEqual(budget.snapshot(), before)

    def test_workbook_text_and_formula_budgets(self):

        inventory = self.validate(
            '<sheetData><row>'
            '<c t="str"><v>ABC</v></c>'
            '<c><f>1+1</f><v>2</v></c>'
            '</row></sheetData>'
        )

        for limit_name, limit, error in (
            (
                "CLIENT_WORKBOOK_MAX_EXPANDED_CHARS",
                8,
                "Excel workbook expanded text budget exceeded",
            ),
            (
                "CLIENT_WORKBOOK_MAX_FORMULA_CHARS",
                6,
                "Excel workbook formula character budget exceeded",
            ),
        ):

            with self.subTest(limit_name=limit_name):

                budget = guard.ClientXlsxWorksheetBudget()

                with patch.object(guard, limit_name, limit):

                    budget.add(inventory)
                    budget.add(inventory)

                    before = budget.snapshot()

                    with self.assertRaisesRegex(
                        guard.ClientXlsxWorksheetError,
                        error,
                    ):

                        budget.add(inventory)

                    self.assertEqual(budget.snapshot(), before)

    def test_workbook_invalid_budget_inventories(self):

        inventory = self.validate(
            '<sheetData><row><c/></row></sheetData>'
        )

        budget = guard.ClientXlsxWorksheetBudget()

        budget.add(inventory)

        before = budget.snapshot()

        invalid = [
            None,
            {},
            {**inventory, "cell_count": True},
            {**inventory, "cell_count": -1},
            {**inventory, "cell_count": 2},
            {**inventory, "shared_string_references": 2},
            {**inventory, "formula_count": 2},
            {**inventory, "expanded_text_characters": "10"},
        ]

        for candidate in invalid:

            with self.subTest(candidate=candidate):

                with self.assertRaisesRegex(
                    guard.ClientXlsxWorksheetError,
                    "Invalid Excel worksheet budget inventory",
                ):

                    budget.add(candidate)

                self.assertEqual(budget.snapshot(), before)










if __name__ == "__main__":
    unittest.main()
