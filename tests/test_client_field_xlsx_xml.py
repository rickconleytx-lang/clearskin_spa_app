"""Permanent standalone Client XLSX XML validation tests."""

import importlib.util
import io
import unittest

from pathlib import Path
from unittest.mock import patch


path = (
    Path(__file__).resolve().parents[1]
    / "services"
    / "client_xlsx_xml.py"
)

spec = importlib.util.spec_from_file_location(
    "_client_xml_validation_test",
    path,
)

guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)


class ClientXlsxXmlTests(unittest.TestCase):

    def validate(self, payload):
        return guard.validate_client_xml_document(
            io.BytesIO(payload)
        )

    def reject(self, payload, expected):

        with self.assertRaises(
            guard.ClientXlsxXmlError
        ) as raised:

            self.validate(payload)

        self.assertEqual(
            str(raised.exception),
            expected,
        )

    def test_valid_utf8_and_utf16_documents(self):

        for encoding in ("UTF-8", "UTF-16"):

            with self.subTest(encoding=encoding):

                document = (
                    '<?xml version="1.0" '
                    f'encoding="{encoding}"?>'
                    '<root xmlns="urn:synthetic">'
                    '<value>Peach &amp; Caf'
                    + chr(233)
                    + '</value></root>'
                )

                result = self.validate(
                    document.encode(encoding)
                )

                self.assertEqual(result["elements"], 2)
                self.assertEqual(result["namespaces"], 1)
                self.assertEqual(result["max_depth"], 2)

    def test_xml_document_size_limit(self):

        payload = b"<root>Peach</root>"

        with patch.object(
            guard, "CLIENT_XML_MAX_BYTES", len(payload)
        ):
            self.validate(payload)

        with patch.object(
            guard, "CLIENT_XML_MAX_BYTES", len(payload) - 1
        ):
            self.reject(
                payload,
                "Excel XML document size limit exceeded.",
            )

    def test_bounded_binary_reads(self):

        class CheckedStream(io.BytesIO):

            def __init__(self, payload):
                super().__init__(payload)
                self.requests = []

            def read(self, size=-1):

                self.requests.append(size)

                if not 0 < size <= 7:
                    raise AssertionError(
                        "Unbounded XML read."
                    )

                return super().read(size)

        payload = (
            b"<root>"
            + b"Peach" * 100
            + b"</root>"
        )

        stream = CheckedStream(payload)

        with patch.object(
            guard, "CLIENT_XML_READ_CHUNK", 7
        ):
            result = guard.validate_client_xml_document(
                stream
            )

        self.assertEqual(
            result["bytes"], len(payload)
        )

        self.assertGreater(len(stream.requests), 1)
        self.assertFalse(stream.closed)

    def test_document_type_rejected(self):

        for encoding in ("utf-8", "utf-16"):

            with self.subTest(encoding=encoding):

                payload = (
                    "<!DOCTYPE root><root/>"
                ).encode(encoding)

                self.reject(
                    payload,
                    "Excel XML document type prohibited.",
                )

    def test_processing_instruction_rejected(self):

        self.reject(
            b"<?synthetic instruction?><root/>",
            "Excel XML processing instruction prohibited.",
        )

    def test_malformed_xml_rejected(self):

        for payload in (
            b"",
            b"<root>",
            b"<root><value></root>",
            b"<root/><second/>",
            b"<root>&unknown;</root>",
        ):

            with self.subTest(payload=payload):

                self.reject(
                    payload,
                    "Invalid Excel XML document.",
                )

    def test_unsupported_xml_encoding(self):

        payload = (
            b'<?xml version="1.0" '
            b'encoding="ISO-8859-1"?><root/>'
        )

        self.reject(
            payload,
            "Unsupported Excel XML encoding.",
        )

    def test_depth_limit(self):

        payload = b"<a><b><c/></b></a>"

        with patch.object(
            guard, "CLIENT_XML_MAX_DEPTH", 3
        ):
            self.validate(payload)

        with patch.object(
            guard, "CLIENT_XML_MAX_DEPTH", 2
        ):
            self.reject(
                payload,
                "Excel XML depth limit exceeded.",
            )

    def test_element_count_limit(self):

        payload = b"<root><a/><b/></root>"

        with patch.object(
            guard, "CLIENT_XML_MAX_ELEMENTS", 3
        ):
            self.validate(payload)

        with patch.object(
            guard, "CLIENT_XML_MAX_ELEMENTS", 2
        ):
            self.reject(
                payload,
                "Excel XML element limit exceeded.",
            )

    def test_attribute_and_namespace_limit(self):

        payload = (
            b'<root xmlns:x="urn:synthetic" '
            b'a="1" b="2"/>'
        )

        with patch.object(
            guard, "CLIENT_XML_MAX_ATTRIBUTES", 3
        ):
            self.validate(payload)

        with patch.object(
            guard, "CLIENT_XML_MAX_ATTRIBUTES", 2
        ):
            self.reject(
                payload,
                "Excel XML attribute limit exceeded.",
            )

    def test_attribute_character_limit(self):

        payload = b'<root a="12345"/>'

        with patch.object(
            guard, "CLIENT_XML_MAX_ATTRIBUTE_CHARS", 6
        ):
            self.validate(payload)

        with patch.object(
            guard, "CLIENT_XML_MAX_ATTRIBUTE_CHARS", 5
        ):
            self.reject(
                payload,
                "Excel XML attribute character limit exceeded.",
            )

    def test_element_text_limit_across_chunks(self):

        payload = b"<root>1234567890</root>"

        with patch.object(
            guard, "CLIENT_XML_READ_CHUNK", 3
        ):

            with patch.object(
                guard, "CLIENT_XML_MAX_ELEMENT_TEXT", 10
            ):
                self.validate(payload)

            with patch.object(
                guard, "CLIENT_XML_MAX_ELEMENT_TEXT", 9
            ):
                self.reject(
                    payload,
                    "Excel XML element text limit exceeded.",
                )

    def test_total_character_budget(self):

        payload = (
            b'<root a="12"><x>abc</x><y>def</y></root>'
        )

        with patch.object(
            guard, "CLIENT_XML_MAX_TOTAL_CHARS", 9
        ):
            result = self.validate(payload)
            self.assertEqual(result["characters"], 9)

        with patch.object(
            guard, "CLIENT_XML_MAX_TOTAL_CHARS", 8
        ):
            self.reject(
                payload,
                "Excel XML character budget exceeded.",
            )

    def test_name_limit_and_safe_errors(self):

        payload = (
            b"<SYNTHETIC_PRIVATE_NAME/>"
        )

        with patch.object(
            guard, "CLIENT_XML_MAX_NAME_CHARS", 5
        ):
            self.reject(
                payload,
                "Excel XML name limit exceeded.",
            )

        self.reject(
            b"<SYNTHETIC_PRIVATE_NAME>",
            "Invalid Excel XML document.",
        )



    def test_remaining_element_budget(self):

        payload = b"<root><a/><b/></root>"

        result = guard.validate_client_xml_document(
            io.BytesIO(payload),
            remaining_elements=3,
        )

        self.assertEqual(result["elements"], 3)

        for allowance in (0, 2):

            with self.subTest(allowance=allowance):

                with self.assertRaises(
                    guard.ClientXlsxXmlError
                ) as raised:

                    guard.validate_client_xml_document(
                        io.BytesIO(payload),
                        remaining_elements=allowance,
                    )

                self.assertEqual(
                    str(raised.exception),
                    "Excel package XML element budget exceeded.",
                )

    def test_remaining_character_budget(self):

        payload = b'<root a="12">abc</root>'

        result = guard.validate_client_xml_document(
            io.BytesIO(payload),
            remaining_characters=6,
        )

        self.assertEqual(result["characters"], 6)

        with self.assertRaises(
            guard.ClientXlsxXmlError
        ) as raised:

            guard.validate_client_xml_document(
                io.BytesIO(payload),
                remaining_characters=5,
            )

        self.assertEqual(
            str(raised.exception),
            "Excel package XML character budget exceeded.",
        )

        result = guard.validate_client_xml_document(
            io.BytesIO(b"<root/>"),
            remaining_characters=0,
        )

        self.assertEqual(result["characters"], 0)

    def test_remaining_budget_stops_stream_early(self):

        fixtures = (
            (
                b"<root>" + b"<x/>" * 10000 + b"</root>",
                {"remaining_elements": 1},
                "Excel package XML element budget exceeded.",
            ),
            (
                b"<root>" + b"x" * 40000 + b"</root>",
                {"remaining_characters": 10},
                "Excel package XML character budget exceeded.",
            ),
        )

        for payload, limits, expected in fixtures:

            with self.subTest(limits=limits):

                stream = io.BytesIO(payload)

                with patch.object(
                    guard, "CLIENT_XML_READ_CHUNK", 16
                ):

                    with self.assertRaises(
                        guard.ClientXlsxXmlError
                    ) as raised:

                        guard.validate_client_xml_document(
                            stream,
                            **limits,
                        )

                self.assertEqual(
                    str(raised.exception),
                    expected,
                )

                self.assertGreater(stream.tell(), 0)
                self.assertLess(stream.tell(), len(payload))
                self.assertFalse(stream.closed)

    def test_invalid_remaining_budgets(self):

        for name in (
            "remaining_elements",
            "remaining_characters",
        ):

            for value in (-1, True, 1.5, "10"):

                with self.subTest(name=name, value=value):

                    stream = io.BytesIO(b"<root/>")

                    with self.assertRaises(
                        guard.ClientXlsxXmlError
                    ) as raised:

                        guard.validate_client_xml_document(
                            stream,
                            **{name: value},
                        )

                    self.assertEqual(
                        str(raised.exception),
                        "Invalid Excel XML budget.",
                    )

                    self.assertEqual(stream.tell(), 0)

if __name__ == "__main__":
    unittest.main()
