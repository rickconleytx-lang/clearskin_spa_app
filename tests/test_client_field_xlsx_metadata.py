"""Permanent standalone Client XLSX metadata tests."""

import importlib
import sys
import types
import unittest

from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree


package_name = "_psp_standalone_metadata_tests"

package = types.ModuleType(package_name)

package.__path__ = [
    str(Path(__file__).resolve().parents[1] / "services")
]

sys.modules[package_name] = package

try:

    guard = importlib.import_module(
        package_name + ".client_xlsx_metadata"
    )

finally:

    for name in tuple(sys.modules):

        if name == package_name or name.startswith(package_name + "."):
            del sys.modules[name]


def serialize(root):
    return ElementTree.tostring(root, encoding="utf-8")


def core():

    return ElementTree.fromstring(
        f'<coreProperties xmlns="{guard.CORE_NS}" '
        'xmlns:dc="http://purl.org/dc/elements/1.1/">'
        '<dc:title>Synthetic title</dc:title>'
        '<dc:creator>Synthetic creator</dc:creator>'
        '</coreProperties>'
    )


def custom():

    return ElementTree.fromstring(
        f'<Properties xmlns="{guard.CUSTOM_NS}" '
        f'xmlns:vt="{guard.VARIANT_NS}">'
        '<property fmtid="{D5CDD505-2E9C-101B-9397-08002B2CF9AE}" '
        'pid="2" name="Synthetic Property">'
        '<vt:lpwstr>Synthetic value</vt:lpwstr>'
        '</property>'
        '</Properties>'
    )


class ClientXlsxMetadataTests(unittest.TestCase):

    def validate(self, root, part):

        return guard.validate_client_xlsx_metadata(
            serialize(root), part
        )

    def reject(self, root, part, expected):

        with self.assertRaises(
            guard.ClientXlsxMetadataError
        ) as raised:

            self.validate(root, part)

        self.assertEqual(str(raised.exception), expected)

    def test_valid_core_properties(self):

        result = self.validate(core(), guard.CORE_PART)

        self.assertEqual(result["property_count"], 2)
        self.assertEqual(result["elements"], 3)

        self.assertNotIn("Synthetic title", repr(result))

    def test_valid_extended_properties_and_theme(self):

        for part in (
            guard.EXTENDED_PART, guard.THEME_PART
        ):

            with self.subTest(part=part):

                root_tag = guard.PART_LIMITS[part][0]
                root = ElementTree.Element(root_tag)

                result = self.validate(root, part)

                self.assertEqual(result["elements"], 1)
                self.assertIsNone(result["property_count"])

    def test_valid_custom_properties(self):

        result = self.validate(custom(), guard.CUSTOM_PART)

        self.assertEqual(result["property_count"], 1)
        self.assertEqual(result["elements"], 3)

        self.assertNotIn("Synthetic Property", repr(result))
        self.assertNotIn("Synthetic value", repr(result))

    def test_incorrect_document_roots(self):

        for part in guard.PART_LIMITS:

            with self.subTest(part=part):

                self.reject(
                    ElementTree.Element("unexpected"),
                    part,
                    "Invalid Excel metadata document root.",
                )

    def test_unsupported_metadata_part(self):

        with self.assertRaises(
            guard.ClientXlsxMetadataError
        ) as raised:

            guard.validate_client_xlsx_metadata(
                serialize(core()), "unknown.xml"
            )

        self.assertEqual(
            str(raised.exception),
            "Unsupported Excel metadata part.",
        )

    def test_invalid_payload_types(self):

        for payload in (None, "", b"", bytearray(b"<x/>")):

            with self.subTest(payload_type=type(payload).__name__):

                with self.assertRaises(
                    guard.ClientXlsxMetadataError
                ) as raised:

                    guard.validate_client_xlsx_metadata(
                        payload, guard.CORE_PART
                    )

                self.assertEqual(
                    str(raised.exception),
                    "Invalid Excel metadata document.",
                )

    def test_xml_security_precedes_semantic_parsing(self):

        payload = (
            b"<!DOCTYPE coreProperties>"
            + serialize(core())
        )

        with patch.object(
            guard.ElementTree, "fromstring"
        ) as parser:

            with self.assertRaises(
                guard.ClientXlsxMetadataError
            ) as raised:

                guard.validate_client_xlsx_metadata(
                    payload, guard.CORE_PART
                )

            self.assertEqual(
                str(raised.exception),
                "Excel XML document type prohibited.",
            )

            parser.assert_not_called()

    def test_document_byte_limits(self):

        root = core()
        size = len(serialize(root))

        tag, _, elements, chars = (
            guard.PART_LIMITS[guard.CORE_PART]
        )

        with patch.dict(
            guard.PART_LIMITS,
            {guard.CORE_PART: (tag, size, elements, chars)},
        ):

            self.validate(root, guard.CORE_PART)

        with patch.dict(
            guard.PART_LIMITS,
            {guard.CORE_PART: (tag, size - 1, elements, chars)},
        ), patch.object(
            guard, "validate_client_xml_document"
        ) as parser:

            self.reject(
                root,
                guard.CORE_PART,
                "Excel metadata document size limit exceeded.",
            )

            parser.assert_not_called()

    def test_element_and_character_budgets(self):

        root = core()

        tag, size, elements, chars = (
            guard.PART_LIMITS[guard.CORE_PART]
        )

        with patch.dict(
            guard.PART_LIMITS,
            {guard.CORE_PART: (tag, size, 3, chars)},
        ):

            self.validate(root, guard.CORE_PART)

        with patch.dict(
            guard.PART_LIMITS,
            {guard.CORE_PART: (tag, size, 2, chars)},
        ):

            self.reject(
                root,
                guard.CORE_PART,
                "Excel metadata element limit exceeded.",
            )

        with patch.dict(
            guard.PART_LIMITS,
            {guard.CORE_PART: (tag, size, elements, 1)},
        ):

            self.reject(
                root,
                guard.CORE_PART,
                "Excel metadata character budget exceeded.",
            )

    def test_attribute_and_text_limits(self):

        root = custom()

        with patch.object(
            guard,
            "CLIENT_METADATA_MAX_ATTRIBUTE_CHARS",
            4,
        ):

            self.reject(
                root,
                guard.CUSTOM_PART,
                "Excel metadata attribute limit exceeded.",
            )

        root = core()

        with patch.object(
            guard,
            "CLIENT_METADATA_MAX_ELEMENT_TEXT",
            4,
        ):

            self.reject(
                root,
                guard.CORE_PART,
                "Excel metadata text limit exceeded.",
            )

    def test_core_and_custom_structure(self):

        root = core()

        ElementTree.SubElement(root, root[0].tag)

        self.reject(
            root,
            guard.CORE_PART,
            "Invalid Excel core properties structure.",
        )

        root = custom()
        root[0].set("linkTarget", "Synthetic link")

        self.reject(
            root,
            guard.CUSTOM_PART,
            "Invalid Excel custom property structure.",
        )

        root = custom()
        root[0].set("fmtid", "invalid")

        self.reject(
            root,
            guard.CUSTOM_PART,
            "Invalid Excel custom property format identifier.",
        )

        root = custom()
        root[0].set("pid", "-1")

        self.reject(
            root,
            guard.CUSTOM_PART,
            "Invalid Excel custom property identifier.",
        )

        root = custom()
        root[0][0].tag = "{" + guard.VARIANT_NS + "}vector"

        self.reject(
            root,
            guard.CUSTOM_PART,
            "Unsupported Excel custom property value.",
        )

    def test_custom_property_limits_and_duplicates(self):

        root = custom()

        with patch.object(
            guard, "CLIENT_METADATA_MAX_CUSTOM_PROPERTIES", 0
        ):

            self.reject(
                root,
                guard.CUSTOM_PART,
                "Excel custom property count limit exceeded.",
            )

        with patch.object(
            guard, "CLIENT_METADATA_MAX_CUSTOM_VALUE", 4
        ):

            self.reject(
                root,
                guard.CUSTOM_PART,
                "Excel custom property value limit exceeded.",
            )

        with patch.object(
            guard, "CLIENT_METADATA_MAX_PROPERTY_NAME", 4
        ):

            self.reject(
                root,
                guard.CUSTOM_PART,
                "Invalid Excel custom property name.",
            )

        duplicate = custom()[0]
        root.append(duplicate)

        self.reject(
            root,
            guard.CUSTOM_PART,
            "Duplicate Excel custom property name.",
        )

        duplicate.set("name", "Another property")

        self.reject(
            root,
            guard.CUSTOM_PART,
            "Duplicate Excel custom property identifier.",
        )


if __name__ == "__main__":
    unittest.main()
