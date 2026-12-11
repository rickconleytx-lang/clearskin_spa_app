"""Permanent standalone Client XLSX package preflight tests."""

import importlib
import io
import sys
import types
import unittest
import zipfile

from pathlib import Path
from unittest.mock import patch


# Load the real standalone modules through an isolated package alias.
# Do not execute the application's services package initialization.

package_name = "_psp_standalone_xlsx_package_tests"

package = types.ModuleType(package_name)

package.__path__ = [
    str(Path(__file__).resolve().parents[1] / "services")
]

sys.modules[package_name] = package

try:

    guard = importlib.import_module(
        package_name + ".client_xlsx_package"
    )

finally:

    for name in tuple(sys.modules):

        if (
            name == package_name
            or name.startswith(package_name + ".")
        ):
            del sys.modules[name]


def make_package(entries, include_manifest=True):

    output = io.BytesIO()

    with zipfile.ZipFile(
        output,
        "w",
        compression=zipfile.ZIP_DEFLATED,
    ) as archive:

        if include_manifest:
            archive.writestr(
                "[Content_Types].xml",
                b"<Types/>",
            )

        for name, content in entries:

            archive.writestr(name, content)

    return output.getvalue()


class ClientXlsxPackageTests(unittest.TestCase):

    def reject(self, payload, expected):

        with self.assertRaises(
            guard.ClientXlsxPackageError
        ) as raised:

            guard._validate_client_xlsx_xml_package(
                payload
            )

        self.assertEqual(
            str(raised.exception),
            expected,
        )

    def test_valid_package_all_member_extensions(self):

        payload = make_package([
            ("xl/", b""),
            ("_rels/.rels", b"<Relationships/>"),
            ("xl/data.part", b"<root><v>Peach</v></root>"),
            ("xl/opaque.bin", b"<root/>"),
        ])

        result = guard._validate_client_xlsx_xml_package(
            payload
        )

        self.assertEqual(result["documents"], 4)
        self.assertEqual(result["elements"], 5)
        self.assertEqual(result["characters"], 5)
        self.assertEqual(result["max_depth"], 2)

        self.assertEqual(
            result["bytes"],
            sum(
                len(value)
                for value in (
                    b"<Types/>",
                    b"<Relationships/>",
                    b"<root><v>Peach</v></root>",
                    b"<root/>",
                )
            ),
        )

    def test_archive_validation_precedes_package_opening(self):

        with patch.object(
            guard,
            "validate_client_xlsx_archive",
            side_effect=guard.ClientXlsxArchiveError(
                "Synthetic archive rejection."
            ),
        ) as validator:

            with patch.object(
                guard.zipfile,
                "ZipFile",
            ) as reader:

                self.reject(
                    b"synthetic",
                    "Synthetic archive rejection.",
                )

                validator.assert_called_once_with(
                    b"synthetic"
                )

                reader.assert_not_called()

    def test_real_invalid_archive_rejected(self):

        self.reject(
            b"Not an archive",
            "Unsupported Excel archive signature.",
        )

    def test_content_types_manifest_required(self):

        for entries in (
            [("xl/workbook.xml", b"<workbook/>")],
            [("[content_types].xml", b"<Types/>")],
        ):

            with self.subTest(entries=entries):

                self.reject(
                    make_package(
                        entries,
                        include_manifest=False,
                    ),
                    "Excel package content-types manifest missing.",
                )

    def test_all_parts_subject_to_xml_validation(self):

        for name in (
            "xl/workbook.xml",
            "_rels/.rels",
            "xl/unknown.part",
            "xl/no_extension",
        ):

            with self.subTest(name=name):

                self.reject(
                    make_package([
                        (name, b"<root>"),
                    ]),
                    "Invalid Excel XML document.",
                )

                self.reject(
                    make_package([
                        (
                            name,
                            b"<!DOCTYPE root><root/>",
                        ),
                    ]),
                    "Excel XML document type prohibited.",
                )

    def test_unvalidated_binary_member_rejected(self):

        payload = make_package([
            (
                "xl/media/synthetic.png",
                bytes.fromhex("89504e470d0a1a0a"),
            ),
        ])

        self.reject(
            payload,
            "Invalid Excel XML document.",
        )

    def test_aggregate_xml_element_budget(self):

        payload = make_package([
            ("xl/a.xml", b"<a><b/></a>"),
        ])

        with patch.object(
            guard,
            "CLIENT_PACKAGE_MAX_XML_ELEMENTS",
            3,
        ):

            result = guard._validate_client_xlsx_xml_package(
                payload
            )

            self.assertEqual(result["elements"], 3)

        with patch.object(
            guard,
            "CLIENT_PACKAGE_MAX_XML_ELEMENTS",
            2,
        ):

            self.reject(
                payload,
                "Excel package XML element budget exceeded.",
            )

    def test_aggregate_xml_character_budget(self):

        payload = make_package([
            ("xl/a.xml", b"<a>abc</a>"),
            ("xl/b.xml", b'<b x="de"/>'),
        ])

        with patch.object(
            guard,
            "CLIENT_PACKAGE_MAX_XML_CHARACTERS",
            6,
        ):

            result = guard._validate_client_xlsx_xml_package(
                payload
            )

            self.assertEqual(result["characters"], 6)

        with patch.object(
            guard,
            "CLIENT_PACKAGE_MAX_XML_CHARACTERS",
            5,
        ):

            self.reject(
                payload,
                "Excel package XML character budget exceeded.",
            )

    def test_package_validation_never_extracts_members(self):

        payload = make_package([
            ("xl/workbook.xml", b"<workbook/>"),
        ])

        with patch.object(
            zipfile.ZipFile, "extract"
        ) as extract:

            with patch.object(
                zipfile.ZipFile, "extractall"
            ) as extractall:

                result = guard._validate_client_xlsx_xml_package(
                    payload
                )

                self.assertEqual(result["documents"], 2)

                extract.assert_not_called()
                extractall.assert_not_called()



    def test_remaining_budgets_passed_to_each_document(self):

        payload = make_package([
            ("xl/a.xml", b"<a><b/>abc</a>"),
            ("xl/b.xml", b"<b>de</b>"),
        ])

        with patch.object(
            guard,
            "CLIENT_PACKAGE_MAX_XML_ELEMENTS",
            4,
        ), patch.object(
            guard,
            "CLIENT_PACKAGE_MAX_XML_CHARACTERS",
            5,
        ), patch.object(
            guard,
            "validate_client_xml_document",
            wraps=guard.validate_client_xml_document,
        ) as validator:

            result = guard._validate_client_xlsx_xml_package(
                payload
            )

        self.assertEqual(result["documents"], 3)
        self.assertEqual(result["elements"], 4)
        self.assertEqual(result["characters"], 5)

        allowances = [
            call.kwargs
            for call in validator.call_args_list
        ]

        self.assertEqual(
            allowances,
            [
                {
                    "remaining_elements": 4,
                    "remaining_characters": 5,
                },
                {
                    "remaining_elements": 3,
                    "remaining_characters": 5,
                },
                {
                    "remaining_elements": 1,
                    "remaining_characters": 2,
                },
            ],
        )

    def test_package_stops_after_budget_rejection(self):

        payload = make_package([
            ("xl/a.xml", b"<a><b/>abc</a>"),
            ("xl/b.xml", b"<b>de</b>"),
        ])

        cases = (
            (
                "CLIENT_PACKAGE_MAX_XML_ELEMENTS",
                2,
                "Excel package XML element budget exceeded.",
            ),
            (
                "CLIENT_PACKAGE_MAX_XML_CHARACTERS",
                1,
                "Excel package XML character budget exceeded.",
            ),
        )

        for setting, allowance, expected in cases:

            with self.subTest(setting=setting):

                with patch.object(
                    guard, setting, allowance
                ), patch.object(
                    guard,
                    "validate_client_xml_document",
                    wraps=guard.validate_client_xml_document,
                ) as validator:

                    self.reject(payload, expected)

                    self.assertEqual(
                        validator.call_count, 2
                    )


    def _strict_fixture(
        self,
        extra_declarations="",
        extra_entries=(),
    ):

        namespace = (
            "http://schemas.openxmlformats.org/"
            "package/2006/content-types"
        )

        workbook_type = (
            "application/vnd.openxmlformats-officedocument."
            "spreadsheetml.sheet.main+xml"
        )

        declarations = (
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" '
            f'ContentType="{workbook_type}"/>'
        )

        manifest = (
            f'<Types xmlns="{namespace}">'
            + declarations
            + extra_declarations
            + "</Types>"
        ).encode("utf-8")

        return make_package(
            [
                ("[Content_Types].xml", manifest),
                ("xl/workbook.xml", b"<workbook/>"),
                (
                    "xl/worksheets/sheet1.xml",
                    b"<worksheet/>",
                ),
                *extra_entries,
            ],
            include_manifest=False,
        )

    def _reject_strict(self, payload, expected):

        with self.assertRaises(
            guard.ClientXlsxPackageError
        ) as raised:

            guard.validate_client_xlsx_package(
                payload
            )

        self.assertEqual(
            str(raised.exception),
            expected,
        )

    def test_strict_package_returns_manifest_inventory(self):

        payload = self._strict_fixture()

        result = guard.validate_client_xlsx_package(
            payload
        )

        self.assertEqual(result["documents"], 3)

        manifest = result["manifest"]

        self.assertEqual(
            manifest["workbook_part"],
            "xl/workbook.xml",
        )

        self.assertIsNone(
            manifest["shared_strings_part"]
        )

        self.assertEqual(
            manifest["declarations"], 2
        )

        self.assertEqual(
            set(manifest["effective_types"]),
            {
                "xl/workbook.xml",
                "xl/worksheets/sheet1.xml",
            },
        )

    def test_strict_package_rejects_xml_only_manifest(self):

        payload = make_package([
            ("xl/workbook.xml", b"<workbook/>"),
        ])

        result = guard._validate_client_xlsx_xml_package(
            payload
        )

        self.assertEqual(result["documents"], 2)

        self._reject_strict(
            payload,
            "Invalid Excel manifest structure.",
        )

    def test_strict_package_rejects_duplicate_declarations(self):

        payload = self._strict_fixture(
            extra_declarations=(
                '<Default Extension="xml" '
                'ContentType="application/xml"/>'
            ),
        )

        self._reject_strict(
            payload,
            "Duplicate Excel manifest default.",
        )

    def test_strict_package_requires_member_coverage(self):

        payload = self._strict_fixture(
            extra_entries=(
                ("xl/unmapped.part", b"<root/>"),
            ),
        )

        self._reject_strict(
            payload,
            "Excel manifest member declaration missing.",
        )

    def test_strict_archive_and_xml_checks_precede_manifest(self):

        cases = (
            (
                b"Not an archive",
                "Unsupported Excel archive signature.",
            ),
            (
                self._strict_fixture(
                    extra_entries=(
                        ("xl/invalid.xml", b"<root>"),
                    ),
                ),
                "Invalid Excel XML document.",
            ),
        )

        for payload, expected in cases:

            with self.subTest(expected=expected):

                with patch.object(
                    guard,
                    "validate_client_xlsx_manifest",
                ) as semantic_validator:

                    self._reject_strict(
                        payload, expected
                    )

                    semantic_validator.assert_not_called()

    def test_strict_manifest_size_preflight(self):

        payload = self._strict_fixture()

        with patch.object(
            guard,
            "CLIENT_MANIFEST_MAX_BYTES",
            8,
        ), patch.object(
            guard,
            "validate_client_xml_document",
        ) as xml_validator, patch.object(
            guard,
            "validate_client_xlsx_manifest",
        ) as semantic_validator:

            self._reject_strict(
                payload,
                "Excel manifest size limit exceeded.",
            )

            xml_validator.assert_not_called()
            semantic_validator.assert_not_called()

    def test_strict_manifest_error_translation(self):

        payload = self._strict_fixture()

        with patch.object(
            guard,
            "validate_client_xlsx_manifest",
            side_effect=guard.ClientXlsxManifestError(
                "Synthetic manifest rejection."
            ),
        ) as semantic_validator:

            self._reject_strict(
                payload,
                "Synthetic manifest rejection.",
            )

            semantic_validator.assert_called_once()

    def test_strict_public_entry_has_no_manifest_bypass(self):

        payload = self._strict_fixture()

        with self.assertRaises(TypeError):

            guard.validate_client_xlsx_package(
                payload,
                semantic_manifest=False,
            )

if __name__ == "__main__":
    unittest.main()
