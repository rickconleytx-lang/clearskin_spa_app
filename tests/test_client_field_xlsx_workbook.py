"""Permanent standalone Client XLSX workbook metadata tests."""

import importlib
import sys
import types
import unittest

from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree


package_name = "_psp_standalone_workbook_tests"

package = types.ModuleType(package_name)

package.__path__ = [
    str(Path(__file__).resolve().parents[1] / "services")
]

sys.modules[package_name] = package

try:

    guard = importlib.import_module(
        package_name + ".client_xlsx_workbook"
    )

finally:

    for name in tuple(sys.modules):

        if name == package_name or name.startswith(package_name + "."):
            del sys.modules[name]


P = guard.PREFIX


def fixture():

    return ElementTree.fromstring(
        f'<workbook xmlns="{guard.SHEET_NS}">'
        '<workbookPr date1904="0"/>'
        '<bookViews>'
        '<workbookView activeTab="1" firstSheet="0"/>'
        '</bookViews>'
        '<sheets>'
        '<sheet name="First" sheetId="1"/>'
        '<sheet name="Second" sheetId="2"/>'
        '<sheet name="Hidden" sheetId="3" state="hidden"/>'
        '</sheets>'
        '<definedNames>'
        '<definedName name="SyntheticName">First!$A$1</definedName>'
        '<definedName name="SyntheticName" localSheetId="1">'
        'Second!$A$1</definedName>'
        '</definedNames>'
        '</workbook>'
    )


def serialize(root):
    return ElementTree.tostring(root, encoding="utf-8")


class ClientXlsxWorkbookTests(unittest.TestCase):

    def validate(self, root):

        return guard.validate_client_xlsx_workbook_metadata(
            serialize(root)
        )

    def reject(self, root, expected):

        with self.assertRaises(
            guard.ClientXlsxWorkbookError
        ) as raised:

            self.validate(root)

        self.assertEqual(str(raised.exception), expected)

    def test_valid_nonfirst_active_worksheet(self):

        result = self.validate(fixture())

        self.assertEqual(result["worksheet_count"], 3)
        self.assertEqual(result["active_sheet_index"], 1)
        self.assertEqual(result["view_count"], 1)
        self.assertEqual(result["defined_name_count"], 2)
        self.assertEqual(result["global_defined_name_count"], 1)
        self.assertEqual(result["local_defined_name_count"], 1)
        self.assertFalse(result["date1904"])

        self.assertNotIn("SyntheticName", repr(result))
        self.assertNotIn("Second!", repr(result))

    def test_default_active_worksheet(self):

        for mode in ("omitted", "empty", "default"):

            with self.subTest(mode=mode):

                root = fixture()
                views = root.find(P + "bookViews")

                if mode == "omitted":
                    root.remove(views)
                elif mode == "empty":
                    views.clear()
                else:
                    views[0].attrib.pop("activeTab")

                self.assertEqual(
                    self.validate(root)["active_sheet_index"], 0
                )

    def test_invalid_active_worksheet_indexes(self):

        for value in (
            "-1", "3", "1.5", "invalid", "+1", "01", "",
        ):

            with self.subTest(value=value):

                root = fixture()
                root.find(P + "bookViews")[0].set("activeTab", value)

                self.reject(
                    root,
                    "Invalid Excel active worksheet index.",
                )

    def test_hidden_active_worksheet_rejected(self):

        for state in ("hidden", "veryHidden"):

            with self.subTest(state=state):

                root = fixture()
                root.find(P + "sheets")[2].set("state", state)
                root.find(P + "bookViews")[0].set("activeTab", "2")

                self.reject(
                    root,
                    "Excel active worksheet is not visible.",
                )

        root = fixture()
        root.remove(root.find(P + "bookViews"))
        root.find(P + "sheets")[0].set("state", "hidden")

        self.reject(
            root,
            "Excel active worksheet is not visible.",
        )

    def test_multiple_workbook_views(self):

        root = fixture()
        views = root.find(P + "bookViews")

        extra = ElementTree.SubElement(
            views,
            P + "workbookView",
            {"activeTab": "1", "firstSheet": "0"},
        )

        self.assertEqual(self.validate(root)["view_count"], 2)

        extra.set("activeTab", "0")

        self.reject(
            root,
            "Conflicting Excel active worksheet declarations.",
        )

        extra.attrib.pop("activeTab")

        self.reject(
            root,
            "Conflicting Excel active worksheet declarations.",
        )

    def test_workbook_view_structure(self):

        root = fixture()

        ElementTree.SubElement(
            root.find(P + "bookViews")[0],
            P + "activeTab",
        )

        self.reject(
            root,
            "Invalid Excel workbook view structure.",
        )

        root = fixture()
        root.find(P + "bookViews")[0].set("minimized", "invalid")

        self.reject(
            root,
            "Invalid Excel workbook view boolean.",
        )

    def test_workbook_view_limit(self):

        root = fixture()

        with patch.object(
            guard, "CLIENT_WORKBOOK_MAX_VIEWS", 1
        ):

            self.validate(root)

            ElementTree.SubElement(
                root.find(P + "bookViews"),
                P + "workbookView",
                {"activeTab": "1"},
            )

            self.reject(
                root,
                "Excel workbook view limit exceeded.",
            )

    def test_first_worksheet_index(self):

        for value in ("-1", "3", "invalid", "1.5"):

            with self.subTest(value=value):

                root = fixture()
                root.find(P + "bookViews")[0].set("firstSheet", value)

                self.reject(
                    root,
                    "Invalid Excel first worksheet index.",
                )

    def test_excel_date_systems(self):

        for value, expected in (
            ("0", False),
            ("false", False),
            ("1", True),
            ("true", True),
            (None, False),
        ):

            with self.subTest(value=value):

                root = fixture()
                properties = root.find(P + "workbookPr")

                if value is None:
                    properties.attrib.pop("date1904")
                else:
                    properties.set("date1904", value)

                self.assertIs(
                    self.validate(root)["date1904"], expected
                )

        root = fixture()
        root.remove(root.find(P + "workbookPr"))

        self.assertFalse(self.validate(root)["date1904"])

    def test_invalid_date_system_and_structure(self):

        for value in ("invalid", "2", "-1", "TRUE", ""):

            with self.subTest(value=value):

                root = fixture()
                root.find(P + "workbookPr").set("date1904", value)

                self.reject(
                    root,
                    "Invalid Excel workbook date system.",
                )

        root = fixture()

        ElementTree.SubElement(
            root.find(P + "workbookPr"),
            P + "date1904",
        )

        self.reject(
            root,
            "Invalid Excel workbook properties structure.",
        )

    def test_defined_name_worksheet_scopes(self):

        for value in ("-1", "3", "invalid", "1.5"):

            with self.subTest(value=value):

                root = fixture()

                root.find(P + "definedNames")[1].set(
                    "localSheetId", value
                )

                self.reject(
                    root,
                    "Invalid Excel defined-name worksheet scope.",
                )

        root = fixture()

        root.find(P + "definedNames")[1].set(
            "localSheetId", "2"
        )

        self.assertEqual(
            self.validate(root)["local_defined_name_count"], 1
        )

    def test_duplicate_defined_names(self):

        root = fixture()
        definitions = root.find(P + "definedNames")

        duplicate = ElementTree.SubElement(
            definitions,
            P + "definedName",
            {"name": "syntheticname", "localSheetId": "1"},
        )

        duplicate.text = "Second!$B$1"

        self.reject(
            root,
            "Duplicate Excel defined-name declaration.",
        )

        duplicate.attrib.pop("localSheetId")

        self.reject(
            root,
            "Duplicate Excel defined-name declaration.",
        )

    def test_defined_name_structure_and_limits(self):

        root = fixture()

        with patch.object(
            guard, "CLIENT_WORKBOOK_MAX_DEFINED_NAMES", 1
        ):

            self.reject(
                root,
                "Excel defined-name count limit exceeded.",
            )

        with patch.object(
            guard, "CLIENT_WORKBOOK_MAX_NAME_CHARS", 3
        ):

            self.reject(
                root,
                "Invalid Excel defined-name identifier.",
            )

        with patch.object(
            guard, "CLIENT_WORKBOOK_MAX_EXPRESSION_CHARS", 3
        ):

            self.reject(
                root,
                "Excel defined-name expression limit exceeded.",
            )

        root = fixture()

        root.find(P + "definedNames")[0].set("xlm", "1")

        self.reject(
            root,
            "Unsupported Excel defined-name feature.",
        )

        root = fixture()
        root.find(P + "definedNames")[0].text = ""

        self.reject(
            root,
            "Invalid Excel defined-name expression.",
        )

        root = fixture()

        ElementTree.SubElement(
            root.find(P + "definedNames")[0],
            P + "unexpected",
        )

        self.reject(
            root,
            "Invalid Excel defined-name structure.",
        )

    def test_xml_security_and_document_limits(self):

        root = fixture()
        payload = serialize(root)

        with patch.object(
            guard, "CLIENT_WORKBOOK_MAX_BYTES", len(payload)
        ):

            self.validate(root)

        with patch.object(
            guard, "CLIENT_WORKBOOK_MAX_BYTES", len(payload) - 1
        ):

            self.reject(
                root,
                "Excel workbook metadata size limit exceeded.",
            )

        with patch.object(
            guard, "CLIENT_WORKBOOK_MAX_ELEMENTS", 2
        ):

            self.reject(
                root,
                "Excel workbook metadata element limit exceeded.",
            )

        with patch.object(
            guard.ElementTree, "fromstring"
        ) as parser:

            with self.assertRaises(
                guard.ClientXlsxWorkbookError
            ) as raised:

                guard.validate_client_xlsx_workbook_metadata(
                    b"<!DOCTYPE workbook>" + payload
                )

            self.assertEqual(
                str(raised.exception),
                "Excel XML document type prohibited.",
            )

            parser.assert_not_called()

        root = fixture()

        ElementTree.SubElement(root, P + "bookViews")

        self.reject(
            root,
            "Invalid Excel workbook metadata structure.",
        )


if __name__ == "__main__":
    unittest.main()
