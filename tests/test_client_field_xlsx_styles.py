"""Permanent standalone Client XLSX stylesheet tests."""

import importlib
import sys
import types
import unittest

from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree


package_name = "_psp_standalone_style_tests"

package = types.ModuleType(package_name)

package.__path__ = [
    str(Path(__file__).resolve().parents[1] / "services")
]

sys.modules[package_name] = package

try:

    guard = importlib.import_module(
        package_name + ".client_xlsx_styles"
    )

finally:

    for name in tuple(sys.modules):

        if (
            name == package_name
            or name.startswith(package_name + ".")
        ):
            del sys.modules[name]


PREFIX = guard.PREFIX


def fixture():

    content = (
        f'<styleSheet xmlns="{guard.SHEET_NS}">'
        '<numFmts count="1">'
        '<numFmt numFmtId="164" formatCode="yyyy-mm-dd"/>'
        '</numFmts>'
        '<fonts count="1"><font/></fonts>'
        '<fills count="1"><fill><patternFill/></fill></fills>'
        '<borders count="1"><border/></borders>'
        '<cellStyleXfs count="1">'
        '<xf numFmtId="0" fontId="0" fillId="0" borderId="0"/>'
        '</cellStyleXfs>'
        '<cellXfs count="2">'
        '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
        '<xf numFmtId="164" fontId="0" fillId="0" borderId="0" xfId="0"/>'
        '</cellXfs>'
        '<cellStyles count="1">'
        '<cellStyle name="Normal" xfId="0" builtinId="0"/>'
        '</cellStyles>'
        '<tableStyles count="0" defaultTableStyle="TableStyleMedium2"/>'
        '<colors><indexedColors>'
        '<rgbColor rgb="00000000"/>'
        '</indexedColors></colors>'
        '</styleSheet>'
    )

    return ElementTree.fromstring(content)


def serialize(root):

    return ElementTree.tostring(root, encoding="utf-8")


class ClientXlsxStyleTests(unittest.TestCase):

    def validate(self, root):

        return guard.validate_client_xlsx_styles(
            serialize(root)
        )

    def reject(self, root, expected):

        with self.assertRaises(
            guard.ClientXlsxStyleError
        ) as raised:

            self.validate(root)

        self.assertEqual(str(raised.exception), expected)

    def test_valid_stylesheet_inventory(self):

        result = self.validate(fixture())

        self.assertEqual(result["cell_style_count"], 2)
        self.assertEqual(result["base_style_count"], 1)

        self.assertEqual(
            result["custom_number_format_count"], 1
        )

        self.assertEqual(
            result["collections"]["fonts"], 1
        )

        self.assertEqual(
            result["collections"]["colors"], 1
        )

        self.assertNotIn("yyyy-mm-dd", repr(result))
        self.assertNotIn("Normal", repr(result))

    def test_missing_count_declarations(self):

        root = fixture()

        for child in root:
            child.attrib.pop("count", None)

        result = self.validate(root)

        self.assertEqual(result["cell_style_count"], 2)

    def test_invalid_and_inconsistent_counts(self):

        for value, expected in (
            ("invalid", "Invalid Excel stylesheet count declaration."),
            ("-1", "Invalid Excel stylesheet count declaration."),
            ("+1", "Invalid Excel stylesheet count declaration."),
            ("01", "Invalid Excel stylesheet count declaration."),
            ("0", "Excel stylesheet collection count mismatch."),
            ("2", "Excel stylesheet collection count mismatch."),
            ("257", "Invalid Excel stylesheet count declaration."),
        ):

            with self.subTest(value=value):

                root = fixture()
                root.find(PREFIX + "fonts").set("count", value)

                self.reject(root, expected)

    def test_required_collections(self):

        for name in guard.REQUIRED_COLLECTIONS:

            with self.subTest(name=name):

                root = fixture()
                root.remove(root.find(PREFIX + name))

                self.reject(
                    root,
                    "Required Excel stylesheet collection missing.",
                )

    def test_duplicate_and_unsupported_collections(self):

        root = fixture()

        ElementTree.SubElement(root, PREFIX + "fonts")

        self.reject(
            root,
            "Duplicate Excel stylesheet collection.",
        )

        root = fixture()

        ElementTree.SubElement(root, PREFIX + "extLst")

        self.reject(
            root,
            "Unsupported Excel stylesheet extension.",
        )

        root = fixture()

        ElementTree.SubElement(root, PREFIX + "unknown")

        self.reject(
            root,
            "Unsupported Excel stylesheet collection.",
        )

    def test_collection_and_entry_limits(self):

        root = fixture()

        with patch.dict(
            guard.COLLECTION_LIMITS,
            {"cellXfs": ("xf", 2)},
        ):

            self.validate(root)

        with patch.dict(
            guard.COLLECTION_LIMITS,
            {"cellXfs": ("xf", 1)},
        ):

            self.reject(
                root,
                "Excel stylesheet collection limit exceeded.",
            )

        with patch.object(
            guard, "CLIENT_STYLE_MAX_ENTRY_ELEMENTS", 1
        ):

            self.reject(
                root,
                "Excel stylesheet entry element limit exceeded.",
            )

    def test_document_and_xml_resource_limits(self):

        root = fixture()
        payload = serialize(root)

        with patch.object(
            guard, "CLIENT_STYLE_MAX_BYTES", len(payload)
        ):

            self.validate(root)

        with patch.object(
            guard, "CLIENT_STYLE_MAX_BYTES", len(payload) - 1
        ):

            self.reject(
                root,
                "Excel stylesheet document size limit exceeded.",
            )

        with patch.object(
            guard, "CLIENT_STYLE_MAX_ELEMENTS", 2
        ):

            self.reject(
                root,
                "Excel stylesheet element limit exceeded.",
            )

    def test_custom_number_format_validation(self):

        root = fixture()

        formats = root.find(PREFIX + "numFmts")

        ElementTree.SubElement(
            formats,
            PREFIX + "numFmt",
            {
                "numFmtId": "164",
                "formatCode": "0.00",
            },
        )

        formats.set("count", "2")

        self.reject(
            root,
            "Duplicate Excel custom number format identifier.",
        )

        root = fixture()

        formats = root.find(PREFIX + "numFmts")
        formats[0].set("numFmtId", "1")

        self.reject(
            root,
            "Invalid Excel custom number format identifier.",
        )

        root = fixture()

        with patch.object(
            guard, "CLIENT_STYLE_MAX_FORMAT_CHARS", 3
        ):

            self.reject(
                root,
                "Excel custom number format length limit exceeded.",
            )

    def test_style_reference_validation(self):

        for attribute in (
            "fontId", "fillId", "borderId", "xfId",
        ):

            for value, expected in (
                ("-1", "Invalid Excel stylesheet reference."),
                ("1", "Excel stylesheet reference outside collection."),
                ("1.5", "Invalid Excel stylesheet reference."),
            ):

                with self.subTest(
                    attribute=attribute, value=value
                ):

                    root = fixture()

                    style = root.find(PREFIX + "cellXfs")[0]

                    style.set(attribute, value)

                    self.reject(root, expected)

        root = fixture()

        style = root.find(PREFIX + "cellXfs")[0]

        style.set("numFmtId", "165")

        self.reject(
            root,
            "Excel custom number format reference missing.",
        )

        root = fixture()

        style = root.find(PREFIX + "cellStyleXfs")[0]

        style.set("fontId", "-1")

        self.reject(
            root,
            "Invalid Excel stylesheet reference.",
        )

    def test_named_style_references(self):

        root = fixture()

        named = root.find(PREFIX + "cellStyles")[0]

        named.set("xfId", "-1")

        self.reject(
            root,
            "Invalid Excel stylesheet reference.",
        )

        root = fixture()

        named = root.find(PREFIX + "cellStyles")[0]

        named.set("xfId", "1")

        self.reject(
            root,
            "Excel stylesheet reference outside collection.",
        )

        root = fixture()

        collection = root.find(PREFIX + "cellStyles")

        ElementTree.SubElement(
            collection,
            PREFIX + "cellStyle",
            {"name": "normal", "xfId": "0"},
        )

        collection.set("count", "2")

        self.reject(
            root,
            "Duplicate Excel named style name.",
        )

    def test_namespace_and_auxiliary_collection_protection(self):

        root = fixture()

        font = root.find(PREFIX + "fonts")[0]

        ElementTree.SubElement(font, "{urn:wrong}b")

        self.reject(
            root,
            "Invalid Excel stylesheet namespace.",
        )

        root = fixture()

        table = root.find(PREFIX + "tableStyles")

        ElementTree.SubElement(table, PREFIX + "tableStyle")
        table.set("count", "1")

        self.reject(
            root,
            "Unsupported Excel custom table styles.",
        )

        root = fixture()

        with patch.object(
            guard, "CLIENT_STYLE_MAX_COLOR_ENTRIES", 0
        ):

            self.reject(
                root,
                "Excel stylesheet color limit exceeded.",
            )

        root = fixture()

        root.find(PREFIX + "fonts")[0].set("name", "x" * 513)

        self.reject(
            root,
            "Excel stylesheet attribute limit exceeded.",
        )

    def test_xml_security_precedes_semantic_parsing(self):

        payload = b"<!DOCTYPE styleSheet>" + serialize(fixture())

        with patch.object(
            guard.ElementTree, "fromstring"
        ) as parser:

            with self.assertRaises(
                guard.ClientXlsxStyleError
            ) as raised:

                guard.validate_client_xlsx_styles(payload)

            self.assertEqual(
                str(raised.exception),
                "Excel XML document type prohibited.",
            )

            parser.assert_not_called()

        with self.assertRaises(
            guard.ClientXlsxStyleError
        ) as raised:

            guard.validate_client_xlsx_styles(
                b"<styleSheet/>"
            )

        self.assertEqual(
            str(raised.exception),
            "Invalid Excel stylesheet document root.",
        )


if __name__ == "__main__":
    unittest.main()
