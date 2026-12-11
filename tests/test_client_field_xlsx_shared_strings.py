"""Permanent standalone Client XLSX shared-string tests."""

import importlib
import sys
import types
import unittest

from pathlib import Path
from unittest.mock import patch


package_name = "_psp_standalone_shared_string_tests"

package = types.ModuleType(package_name)

package.__path__ = [
    str(Path(__file__).resolve().parents[1] / "services")
]

sys.modules[package_name] = package

try:

    guard = importlib.import_module(
        package_name + ".client_xlsx_shared_strings"
    )

finally:

    for name in tuple(sys.modules):

        if (
            name == package_name
            or name.startswith(package_name + ".")
        ):
            del sys.modules[name]


def document(content="", attributes=""):

    return (
        f'<sst xmlns="{guard.SHEET_NS}"'
        + (" " + attributes if attributes else "")
        + ">"
        + content
        + "</sst>"
    ).encode("utf-8")


class ClientXlsxSharedStringTests(unittest.TestCase):

    def validate(self, content="", attributes=""):

        return guard.validate_client_xlsx_shared_strings(
            document(content, attributes)
        )

    def reject(self, content, expected, attributes=""):

        with self.assertRaises(
            guard.ClientXlsxSharedStringError
        ) as raised:

            self.validate(content, attributes)

        self.assertEqual(
            str(raised.exception),
            expected,
        )

    def test_valid_plain_unicode_and_empty_strings(self):

        content = (
            "<si><t>000001</t></si>"
            "<si><t>Caf" + chr(233) + "</t></si>"
            '<si><t xml:space="preserve">  abc  </t></si>'
            "<si><t/></si>"
            "<si/>"
        )

        result = self.validate(
            content,
            'count="8" uniqueCount="5"',
        )

        self.assertEqual(result["entries"], 5)

        self.assertEqual(
            result["string_lengths"],
            (6, 4, 7, 0, 0),
        )

        self.assertEqual(result["characters"], 17)
        self.assertEqual(result["max_string_length"], 7)
        self.assertEqual(result["declared_count"], 8)

        self.assertNotIn("000001", repr(result))
        self.assertNotIn("abc", repr(result))

    def test_valid_combined_rich_text(self):

        result = self.validate(
            "<si>"
            "<r><rPr><b/><sz val='12'/></rPr><t>Peach</t></r>"
            "<r><t> Suite</t></r>"
            "</si>"
        )

        self.assertEqual(
            result["string_lengths"],
            (11,),
        )

    def test_missing_count_declarations_and_empty_table(self):

        result = self.validate("<si><t>abc</t></si>")

        self.assertIsNone(result["declared_count"])
        self.assertIsNone(result["declared_unique_count"])

        result = self.validate(
            "",
            'count="0" uniqueCount="0"',
        )

        self.assertEqual(result["entries"], 0)
        self.assertEqual(result["string_lengths"], ())
        self.assertEqual(result["max_string_length"], 0)

    def test_invalid_count_declarations(self):

        for value in (
            "-1", "1.5", "invalid", " 1", "+1", "01",
        ):

            for attribute in ("count", "uniqueCount"):

                with self.subTest(
                    value=value,
                    attribute=attribute,
                ):

                    self.reject(
                        "<si><t>abc</t></si>",
                        "Invalid Excel shared-string count declaration.",
                        f'{attribute}="{value}"',
                    )

    def test_inconsistent_count_declarations(self):

        content = "<si><t>abc</t></si>"

        for value in ("0", "2"):

            self.reject(
                content,
                "Excel shared-string unique count mismatch.",
                f'uniqueCount="{value}"',
            )

        self.reject(
            content,
            "Excel shared-string total count mismatch.",
            'count="0"',
        )

    def test_declared_count_limits(self):

        for attributes in (
            'count="1000001"',
            'uniqueCount="100001"',
        ):

            self.reject(
                "",
                "Excel shared-string declared count limit exceeded.",
                attributes,
            )

    def test_actual_entry_limit(self):

        content = "<si><t>a</t></si>" * 2

        with patch.object(
            guard, "CLIENT_SHARED_MAX_ENTRIES", 2
        ):

            self.assertEqual(
                self.validate(content)["entries"], 2
            )

        with patch.object(
            guard, "CLIENT_SHARED_MAX_ENTRIES", 1
        ):

            self.reject(
                content,
                "Excel shared-string entry limit exceeded.",
            )

    def test_combined_string_length_limit(self):

        content = (
            "<si><r><t>abc</t></r>"
            "<r><t>def</t></r></si>"
        )

        with patch.object(
            guard, "CLIENT_SHARED_MAX_STRING_CHARS", 6
        ):

            self.assertEqual(
                self.validate(content)["max_string_length"],
                6,
            )

        with patch.object(
            guard, "CLIENT_SHARED_MAX_STRING_CHARS", 5
        ):

            self.reject(
                content,
                "Excel shared-string length limit exceeded.",
            )

    def test_aggregate_character_budget(self):

        content = (
            "<si><t>abc</t></si>"
            "<si><t>def</t></si>"
        )

        with patch.object(
            guard, "CLIENT_SHARED_MAX_TOTAL_CHARS", 6
        ):

            self.assertEqual(
                self.validate(content)["characters"], 6
            )

        with patch.object(
            guard, "CLIENT_SHARED_MAX_TOTAL_CHARS", 5
        ):

            self.reject(
                content,
                "Excel shared-string character budget exceeded.",
            )

    def test_rich_text_run_and_element_limits(self):

        content = (
            "<si><r><t>a</t></r>"
            "<r><t>b</t></r></si>"
        )

        with patch.object(
            guard, "CLIENT_SHARED_MAX_RUNS", 2
        ):

            self.validate(content)

        with patch.object(
            guard, "CLIENT_SHARED_MAX_RUNS", 1
        ):

            self.reject(
                content,
                "Excel shared-string rich-text run limit exceeded.",
            )

        with patch.object(
            guard, "CLIENT_SHARED_MAX_ENTRY_ELEMENTS", 5
        ):

            self.validate(content)

        with patch.object(
            guard, "CLIENT_SHARED_MAX_ENTRY_ELEMENTS", 4
        ):

            self.reject(
                content,
                "Excel shared-string entry element limit exceeded.",
            )

    def test_invalid_shared_string_structures(self):

        cases = (
            (
                "<unexpected/>",
                "Invalid Excel shared-string entry structure.",
            ),
            (
                "<si><si/></si>",
                "Invalid Excel shared-string entry structure.",
            ),
            (
                "<si><t>a</t><t>b</t></si>",
                "Invalid Excel shared-string entry structure.",
            ),
            (
                "<si><t>a</t></si>unexpected<si/>",
                "Invalid Excel shared-string entry structure.",
            ),
            (
                "<si><t>a</t></si>unexpected",
                "Invalid Excel shared-string entry structure.",
            ),
            (
                "<si><rPh><t>a</t></rPh></si>",
                "Unsupported Excel shared-string structure.",
            ),
            (
                "<si><r/></si>",
                "Invalid Excel shared-string rich-text structure.",
            ),
            (
                "<si><t><x/></t></si>",
                "Invalid Excel shared-string text structure.",
            ),
            (
                "<si><r><rPr><unknown/></rPr><t>a</t></r></si>",
                "Invalid Excel shared-string formatting.",
            ),
        )

        for content, expected in cases:

            with self.subTest(expected=expected):

                self.reject(content, expected)

    def test_document_size_and_root_limits(self):

        content = "<si><t>abc</t></si>"
        payload = document(content)

        with patch.object(
            guard, "CLIENT_SHARED_MAX_BYTES", len(payload)
        ):

            self.validate(content)

        with patch.object(
            guard, "CLIENT_SHARED_MAX_BYTES", len(payload) - 1
        ):

            self.reject(
                content,
                "Excel shared-string document size limit exceeded.",
            )

        with self.assertRaises(
            guard.ClientXlsxSharedStringError
        ) as raised:

            guard.validate_client_xlsx_shared_strings(
                b"<sst/>"
            )

        self.assertEqual(
            str(raised.exception),
            "Invalid Excel shared-string document root.",
        )

    def test_xml_security_precedes_table_parsing(self):

        payload = (
            b"<!DOCTYPE sst>"
            + document("<si><t>abc</t></si>")
        )

        with patch.object(
            guard.ElementTree, "iterparse"
        ) as parser:

            with self.assertRaises(
                guard.ClientXlsxSharedStringError
            ) as raised:

                guard.validate_client_xlsx_shared_strings(
                    payload
                )

            self.assertEqual(
                str(raised.exception),
                "Excel XML document type prohibited.",
            )

            parser.assert_not_called()

    def test_utf16_and_conservative_character_accounting(self):

        payload = document(
            "<si><t>x005F_abc</t></si>"
        )

        result = guard.validate_client_xlsx_shared_strings(
            payload.decode("utf-8").encode("utf-16")
        )

        self.assertEqual(
            result["string_lengths"],
            (9,),
        )

        self.assertEqual(result["characters"], 9)


if __name__ == "__main__":
    unittest.main()
