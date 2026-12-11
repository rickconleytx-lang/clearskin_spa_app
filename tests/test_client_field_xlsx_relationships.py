"""Permanent standalone Client XLSX relationship tests."""

import importlib
import sys
import types
import unittest

from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree


package_name = "_psp_standalone_relationship_tests"

package = types.ModuleType(package_name)

package.__path__ = [
    str(Path(__file__).resolve().parents[1] / "services")
]

sys.modules[package_name] = package

try:

    guard = importlib.import_module(
        package_name + ".client_xlsx_relationships"
    )

finally:

    for name in tuple(sys.modules):

        if (
            name == package_name
            or name.startswith(package_name + ".")
        ):
            del sys.modules[name]


ROOT = "_rels/.rels"
WORKBOOK = "xl/workbook.xml"
WORKBOOK_RELS = "xl/_rels/workbook.xml.rels"
SHEET1 = "xl/worksheets/sheet1.xml"
SHEET2 = "xl/worksheets/sheet2.xml"
SHEET_RELS = "xl/worksheets/_rels/sheet1.xml.rels"


def manifest_fixture():

    return {
        "workbook_part": WORKBOOK,
        "shared_strings_part": None,
        "effective_types": {
            ROOT: guard.RELATIONSHIP_TYPE,
            WORKBOOK: guard.WORKBOOK_TYPE,
            WORKBOOK_RELS: guard.RELATIONSHIP_TYPE,
            SHEET1: guard.WORKSHEET_TYPE,
            SHEET2: guard.WORKSHEET_TYPE,
            SHEET_RELS: guard.RELATIONSHIP_TYPE,
            "xl/styles.xml": guard.STYLES_TYPE,
            "xl/theme/theme1.xml": guard.THEME_TYPE,
        },
    }


def declaration(identifier, kind, target, mode=None):

    result = {
        "Id": identifier,
        "Type": kind,
        "Target": target,
    }

    if mode is not None:
        result["TargetMode"] = mode

    return result


def document(*declarations):

    root = ElementTree.Element(
        "Relationships",
        {"xmlns": guard.PACKAGE_REL_NS},
    )

    for attributes in declarations:

        ElementTree.SubElement(
            root, "Relationship", attributes
        )

    return ElementTree.tostring(
        root, encoding="utf-8"
    )


class ClientXlsxRelationshipTests(unittest.TestCase):

    def validate(
        self,
        declarations,
        part=WORKBOOK_RELS,
        manifest=None,
    ):

        return guard.validate_client_xlsx_relationship_document(
            document(*declarations),
            part,
            manifest_fixture() if manifest is None else manifest,
        )

    def reject(
        self,
        declarations,
        expected,
        part=WORKBOOK_RELS,
        manifest=None,
    ):

        with self.assertRaises(
            guard.ClientXlsxRelationshipError
        ) as raised:

            self.validate(
                declarations,
                part,
                manifest,
            )

        self.assertEqual(
            str(raised.exception),
            expected,
        )

    def sheet(self, target="worksheets/sheet1.xml"):

        return declaration(
            "rId1",
            guard.WORKSHEET_REL,
            target,
        )

    def test_valid_root_relationship(self):

        result = self.validate(
            [
                declaration(
                    "rId1",
                    guard.OFFICE_DOCUMENT_REL,
                    WORKBOOK,
                ),
            ],
            ROOT,
        )

        self.assertEqual(result["role"], "root")
        self.assertIsNone(result["source"])

        self.assertEqual(
            result["relationships"]["rId1"]["target"],
            WORKBOOK,
        )

    def test_valid_relative_and_absolute_targets(self):

        result = self.validate([
            self.sheet(),
            declaration(
                "rId2",
                guard.WORKSHEET_REL,
                "/" + SHEET2,
                "Internal",
            ),
            declaration(
                "rId3",
                guard.STYLES_REL,
                "styles.xml",
            ),
        ])

        self.assertEqual(result["declarations"], 3)

        self.assertEqual(
            result["relationships"]["rId1"]["target"],
            SHEET1,
        )

        self.assertEqual(
            result["relationships"]["rId2"]["target"],
            SHEET2,
        )

    def test_duplicate_relationship_identifiers(self):

        self.reject(
            [
                self.sheet(),
                self.sheet("worksheets/sheet2.xml"),
            ],
            "Duplicate Excel relationship identifier.",
        )

    def test_invalid_relationship_identifiers(self):

        for identifier in ("", "bad id", "1invalid"):

            self.reject(
                [
                    declaration(
                        identifier,
                        guard.WORKSHEET_REL,
                        SHEET1,
                    ),
                ],
                "Invalid Excel relationship identifier.",
            )

    def test_missing_and_mismatched_targets(self):

        self.reject(
            [self.sheet("worksheets/missing.xml")],
            "Excel relationship target missing.",
        )

        self.reject(
            [self.sheet("styles.xml")],
            "Excel relationship target content type mismatch.",
        )

    def test_relative_parent_resolution(self):

        manifest = manifest_fixture()

        manifest["effective_types"]["worksheets/sheet.xml"] = (
            guard.WORKSHEET_TYPE
        )

        result = self.validate(
            [self.sheet("../worksheets/sheet.xml")],
            manifest=manifest,
        )

        self.assertEqual(
            result["relationships"]["rId1"]["target"],
            "worksheets/sheet.xml",
        )

    def test_unsafe_internal_targets(self):

        for target in (
            "../../outside.xml",
            "//xl/worksheets/sheet1.xml",
            "/xl/../sheet.xml",
            "worksheets//sheet.xml",
            "worksheets/./sheet.xml",
            "worksheets/sheet%20one.xml",
            "worksheets/sheet.xml?query",
            "https://example.invalid/sheet.xml",
            "worksheets" + chr(92) + "sheet.xml",
        ):

            with self.subTest(target=target):

                self.reject(
                    [self.sheet(target)],
                    "Invalid Excel relationship target.",
                )

    def test_unknown_modes_and_relationship_types(self):

        self.reject(
            [
                declaration(
                    "rId1",
                    guard.WORKSHEET_REL,
                    "worksheets/sheet1.xml",
                    "Unknown",
                ),
            ],
            "Invalid Excel relationship target mode.",
        )

        self.reject(
            [
                declaration(
                    "rId1",
                    guard.OFFICE_REL_NS + "chartsheet",
                    "worksheets/sheet1.xml",
                ),
            ],
            "Unsupported Excel relationship type.",
        )

    def test_external_hyperlink_policy(self):

        result = self.validate(
            [
                declaration(
                    "rId1",
                    guard.HYPERLINK_REL,
                    "https://example.invalid/synthetic",
                    "External",
                ),
            ],
            SHEET_RELS,
        )

        self.assertEqual(
            result["external_hyperlinks"], 1
        )

        self.assertIsNone(
            result["relationships"]["rId1"]["target"]
        )

        for target in (
            "file:///synthetic",
            "ftp://example.invalid/synthetic",
            "https://",
            "https://user@example.invalid/",
            "https://example.invalid:99999/",
        ):

            with self.subTest(target=target):

                self.reject(
                    [
                        declaration(
                            "rId1",
                            guard.HYPERLINK_REL,
                            target,
                            "External",
                        ),
                    ],
                    "Invalid Excel hyperlink target.",
                    SHEET_RELS,
                )

        self.reject(
            [
                declaration(
                    "rId1",
                    guard.OFFICE_REL_NS + "externalLink",
                    "https://example.invalid/synthetic",
                    "External",
                ),
            ],
            "Unsupported Excel external relationship.",
        )

    def test_relationship_source_and_cardinality(self):

        self.reject(
            [],
            "Excel package workbook relationship missing.",
            ROOT,
        )

        self.reject(
            [],
            "Excel workbook worksheet relationship missing.",
        )

        self.reject(
            [],
            "Invalid Excel relationship content type.",
            "xl/_rels/unknown.xml.rels",
        )

        self.reject(
            [
                self.sheet(),
                declaration(
                    "rId2",
                    guard.WORKSHEET_REL,
                    "/" + SHEET1,
                ),
            ],
            "Duplicate Excel relationship target.",
        )

        manifest = manifest_fixture()

        manifest["effective_types"]["xl/second-style.xml"] = (
            guard.STYLES_TYPE
        )

        self.reject(
            [
                self.sheet(),
                declaration(
                    "rId2",
                    guard.STYLES_REL,
                    "styles.xml",
                ),
                declaration(
                    "rId3",
                    guard.STYLES_REL,
                    "second-style.xml",
                ),
            ],
            "Duplicate Excel singleton relationship.",
            manifest=manifest,
        )

    def test_shared_string_relationship_consistency(self):

        manifest = manifest_fixture()

        manifest["shared_strings_part"] = "xl/sharedStrings.xml"

        manifest["effective_types"]["xl/sharedStrings.xml"] = (
            guard.SHARED_STRINGS_TYPE
        )

        self.reject(
            [self.sheet()],
            "Excel shared-string relationship mismatch.",
            manifest=manifest,
        )

        result = self.validate(
            [
                self.sheet(),
                declaration(
                    "rId2",
                    guard.SHARED_STRINGS_REL,
                    "sharedStrings.xml",
                ),
            ],
            manifest=manifest,
        )

        self.assertEqual(
            result["relationships"]["rId2"]["target"],
            "xl/sharedStrings.xml",
        )

    def test_xml_structure_and_resource_limits(self):

        payload = document(self.sheet())

        with patch.object(
            guard,
            "CLIENT_RELATIONSHIP_MAX_BYTES",
            len(payload),
        ):

            self.validate([self.sheet()])

        with patch.object(
            guard,
            "CLIENT_RELATIONSHIP_MAX_BYTES",
            len(payload) - 1,
        ):

            self.reject(
                [self.sheet()],
                "Excel relationship document size limit exceeded.",
            )

        with patch.object(
            guard,
            "CLIENT_RELATIONSHIP_MAX_DECLARATIONS",
            0,
        ):

            self.reject(
                [self.sheet()],
                "Excel relationship declaration limit exceeded.",
            )

        for invalid in (
            b"<Relationships/>",
            b'<Relationships xmlns="urn:wrong"/>',
        ):

            with self.assertRaises(
                guard.ClientXlsxRelationshipError
            ) as raised:

                guard.validate_client_xlsx_relationship_document(
                    invalid,
                    WORKBOOK_RELS,
                    manifest_fixture(),
                )

            self.assertEqual(
                str(raised.exception),
                "Invalid Excel relationship structure.",
            )

        with patch.object(
            guard.ElementTree, "fromstring"
        ) as parser:

            with self.assertRaises(
                guard.ClientXlsxRelationshipError
            ) as raised:

                guard.validate_client_xlsx_relationship_document(
                    b"<!DOCTYPE Relationships>" + payload,
                    WORKBOOK_RELS,
                    manifest_fixture(),
                )

            self.assertEqual(
                str(raised.exception),
                "Excel XML document type prohibited.",
            )

            parser.assert_not_called()


if __name__ == "__main__":
    unittest.main()
