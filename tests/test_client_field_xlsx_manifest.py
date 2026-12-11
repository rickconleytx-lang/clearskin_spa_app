"""Permanent standalone Client XLSX manifest tests."""

import importlib
import sys
import types
import unittest

from pathlib import Path
from unittest.mock import patch


package_name = "_psp_standalone_manifest_tests"

package = types.ModuleType(package_name)

package.__path__ = [
    str(Path(__file__).resolve().parents[1] / "services")
]

sys.modules[package_name] = package

try:

    guard = importlib.import_module(
        package_name + ".client_xlsx_manifest"
    )

finally:

    for name in tuple(sys.modules):

        if (
            name == package_name
            or name.startswith(package_name + ".")
        ):
            del sys.modules[name]


DEFAULTS = (
    '<Default Extension="xml" ContentType="application/xml"/>'
    '<Default Extension="rels" '
    f'ContentType="{guard.RELATIONSHIP_TYPE}"/>'
)

WORKBOOK = (
    '<Override PartName="/xl/workbook.xml" '
    f'ContentType="{guard.WORKBOOK_TYPE}"/>'
)

MEMBERS = {
    "[Content_Types].xml",
    "_rels/.rels",
    "xl/workbook.xml",
    "xl/worksheets/sheet1.xml",
}


def document(declarations):

    return (
        f'<Types xmlns="{guard.CONTENT_TYPES_NS}">'
        + declarations
        + "</Types>"
    ).encode("utf-8")


class ClientXlsxManifestTests(unittest.TestCase):

    def validate(self, declarations, members=None):

        return guard.validate_client_xlsx_manifest(
            document(declarations),
            MEMBERS if members is None else members,
        )

    def reject(self, declarations, expected, members=None):

        with self.assertRaises(
            guard.ClientXlsxManifestError
        ) as raised:

            self.validate(declarations, members)

        self.assertEqual(
            str(raised.exception),
            expected,
        )

    def test_valid_standard_manifest(self):

        result = self.validate(DEFAULTS + WORKBOOK)

        self.assertEqual(
            result["workbook_part"],
            "xl/workbook.xml",
        )

        self.assertIsNone(
            result["shared_strings_part"]
        )

        self.assertEqual(result["declarations"], 3)

        self.assertEqual(
            result["effective_types"]["_rels/.rels"],
            guard.RELATIONSHIP_TYPE,
        )

        self.assertEqual(
            result["effective_types"]["xl/worksheets/sheet1.xml"],
            "application/xml",
        )

    def test_manifest_root_and_structure(self):

        invalid_documents = (
            b"<Types/>",
            b'<Types xmlns="urn:wrong"/>',
            document(DEFAULTS + WORKBOOK + "<Unknown/>"),
            document(DEFAULTS + WORKBOOK + "unexpected"),
            document(
                DEFAULTS + WORKBOOK
                + '<Default Extension="dat" '
                'ContentType="application/xml"><x/></Default>'
            ),
            document(
                DEFAULTS + WORKBOOK
                + '<Default Extension="dat" '
                'ContentType="application/xml" Extra="1"/>'
            ),
        )

        for payload in invalid_documents:

            with self.subTest(payload=payload):

                with self.assertRaises(
                    guard.ClientXlsxManifestError
                ) as raised:

                    guard.validate_client_xlsx_manifest(
                        payload, MEMBERS
                    )

                self.assertEqual(
                    str(raised.exception),
                    "Invalid Excel manifest structure.",
                )

    def test_duplicate_default_declarations(self):

        for extension in ("xml", "XML"):

            self.reject(
                DEFAULTS + WORKBOOK
                + (
                    f'<Default Extension="{extension}" '
                    'ContentType="application/xml"/>'
                ),
                "Duplicate Excel manifest default.",
            )

    def test_duplicate_override_declarations(self):

        self.reject(
            DEFAULTS + WORKBOOK + WORKBOOK,
            "Duplicate Excel manifest override.",
        )

    def test_missing_and_multiple_workbook_declarations(self):

        self.reject(
            DEFAULTS,
            "Excel manifest requires one XLSX workbook.",
        )

        self.reject(
            DEFAULTS + WORKBOOK
            + (
                '<Override PartName="/xl/second.xml" '
                f'ContentType="{guard.WORKBOOK_TYPE}"/>'
            ),
            "Excel manifest requires one XLSX workbook.",
            MEMBERS | {"xl/second.xml"},
        )

    def test_unsupported_workbook_and_default_types(self):

        for content_type in (
            "application/vnd.ms-excel.sheet.macroEnabled.main+xml",
            guard.SPREADSHEET_TYPE_PREFIX + "template.main+xml",
            "application/octet-stream",
        ):

            with self.subTest(content_type=content_type):

                self.reject(
                    DEFAULTS
                    + (
                        '<Override PartName="/xl/workbook.xml" '
                        f'ContentType="{content_type}"/>'
                    ),
                    "Unsupported Excel manifest content type.",
                )

        self.reject(
            DEFAULTS + WORKBOOK
            + (
                '<Default Extension="dat" '
                f'ContentType="{guard.WORKBOOK_TYPE}"/>'
            ),
            "Unsupported Excel manifest default type.",
        )

        self.reject(
            WORKBOOK,
            "Excel manifest default declarations missing.",
        )

    def test_override_targets_and_member_coverage(self):

        self.reject(
            DEFAULTS + WORKBOOK
            + (
                '<Override PartName="/xl/missing.xml" '
                'ContentType="application/xml"/>'
            ),
            "Excel manifest override target missing.",
        )

        self.reject(
            DEFAULTS + WORKBOOK,
            "Excel manifest member declaration missing.",
            MEMBERS | {"xl/unmapped.dat"},
        )

        for part in (
            "xl/extra.xml",
            "/xl/../extra.xml",
            "/xl/extra%20file.xml",
            "/xl/extra.xml?query",
        ):

            self.reject(
                DEFAULTS + WORKBOOK
                + (
                    f'<Override PartName="{part}" '
                    'ContentType="application/xml"/>'
                ),
                "Invalid Excel manifest part name.",
            )

    def test_shared_string_declaration_uniqueness(self):

        declaration = (
            '<Override PartName="/xl/strings.xml" '
            f'ContentType="{guard.SHARED_STRINGS_TYPE}"/>'
        )

        members = MEMBERS | {"xl/strings.xml"}

        result = self.validate(
            DEFAULTS + WORKBOOK + declaration,
            members,
        )

        self.assertEqual(
            result["shared_strings_part"],
            "xl/strings.xml",
        )

        self.reject(
            DEFAULTS + WORKBOOK + declaration
            + (
                '<Override PartName="/xl/second.xml" '
                f'ContentType="{guard.SHARED_STRINGS_TYPE}"/>'
            ),
            "Duplicate Excel shared-string declaration.",
            members | {"xl/second.xml"},
        )

    def test_manifest_size_and_declaration_limits(self):

        payload = document(DEFAULTS + WORKBOOK)

        with patch.object(
            guard, "CLIENT_MANIFEST_MAX_BYTES", len(payload)
        ):

            self.validate(DEFAULTS + WORKBOOK)

        with patch.object(
            guard,
            "CLIENT_MANIFEST_MAX_BYTES",
            len(payload) - 1,
        ):

            self.reject(
                DEFAULTS + WORKBOOK,
                "Excel manifest size limit exceeded.",
            )

        with patch.object(
            guard, "CLIENT_MANIFEST_MAX_DECLARATIONS", 3
        ):

            self.validate(DEFAULTS + WORKBOOK)

        with patch.object(
            guard, "CLIENT_MANIFEST_MAX_DECLARATIONS", 2
        ):

            self.reject(
                DEFAULTS + WORKBOOK,
                "Excel manifest declaration limit exceeded.",
            )

    def test_xml_security_precedes_semantic_parsing(self):

        payload = (
            b"<!DOCTYPE Types>"
            + document(DEFAULTS + WORKBOOK)
        )

        with patch.object(
            guard.ElementTree, "fromstring"
        ) as parser:

            with self.assertRaises(
                guard.ClientXlsxManifestError
            ) as raised:

                guard.validate_client_xlsx_manifest(
                    payload, MEMBERS
                )

            self.assertEqual(
                str(raised.exception),
                "Excel XML document type prohibited.",
            )

            parser.assert_not_called()


if __name__ == "__main__":
    unittest.main()
