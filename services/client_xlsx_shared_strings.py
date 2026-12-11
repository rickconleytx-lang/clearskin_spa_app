"""Standalone shared-string resource protection for Client XLSX."""

import io
import re

from xml.etree import ElementTree

from .client_xlsx_xml import (
    ClientXlsxXmlError,
    validate_client_xml_document,
)


CLIENT_SHARED_MAX_BYTES = 16 * 1024 * 1024
CLIENT_SHARED_MAX_ENTRIES = 100_000
CLIENT_SHARED_MAX_STRING_CHARS = 32_767
CLIENT_SHARED_MAX_TOTAL_CHARS = 8 * 1024 * 1024
CLIENT_SHARED_MAX_RUNS = 128
CLIENT_SHARED_MAX_ENTRY_ELEMENTS = 512
CLIENT_SHARED_MAX_DECLARED_REFERENCES = 1_000_000

SHEET_NS = (
    "http://schemas.openxmlformats.org/"
    "spreadsheetml/2006/main"
)

PREFIX = "{" + SHEET_NS + "}"

XML_SPACE = (
    "{http://www.w3.org/XML/1998/namespace}space"
)

COUNT_PATTERN = re.compile(
    r"(?:0|[1-9][0-9]{0,9})"
)

FORMATTING_TAGS = {
    PREFIX + name
    for name in (
        "rFont",
        "charset",
        "family",
        "b",
        "i",
        "strike",
        "outline",
        "shadow",
        "condense",
        "extend",
        "color",
        "sz",
        "u",
        "vertAlign",
        "scheme",
    )
}


class ClientXlsxSharedStringError(ValueError):
    """Safe shared-string validation error."""


def _fail(message):
    raise ClientXlsxSharedStringError(message)


def _declared_count(value, maximum):

    if value is None:
        return None

    if COUNT_PATTERN.fullmatch(value) is None:
        _fail("Invalid Excel shared-string count declaration.")

    number = int(value)

    if number > maximum:
        _fail("Excel shared-string declared count limit exceeded.")

    return number


def _text_length(element):

    if (
        element.tag != PREFIX + "t"
        or len(element)
        or set(element.attrib) - {XML_SPACE}
        or element.get(XML_SPACE) not in (
            None, "default", "preserve"
        )
        or (element.tail or "").strip()
    ):
        _fail("Invalid Excel shared-string text structure.")

    return len(element.text or "")


def _validate_formatting(element):

    if (
        element.attrib
        or (element.text or "").strip()
        or (element.tail or "").strip()
    ):
        _fail("Invalid Excel shared-string formatting.")

    seen = set()

    for child in element:

        if (
            child.tag not in FORMATTING_TAGS
            or child.tag in seen
            or len(child)
            or (child.text or "").strip()
            or (child.tail or "").strip()
        ):
            _fail("Invalid Excel shared-string formatting.")

        seen.add(child.tag)


def _run_length(element):

    if (
        element.attrib
        or (element.text or "").strip()
        or (element.tail or "").strip()
    ):
        _fail("Invalid Excel shared-string rich-text structure.")

    children = list(element)

    if (
        len(children) == 2
        and children[0].tag == PREFIX + "rPr"
    ):

        _validate_formatting(children[0])

        children = children[1:]

    if (
        len(children) != 1
        or children[0].tag != PREFIX + "t"
    ):
        _fail("Invalid Excel shared-string rich-text structure.")

    return _text_length(children[0])


def _entry_length(element):

    if (
        element.tag != PREFIX + "si"
        or element.attrib
        or (element.text or "").strip()
        or (element.tail or "").strip()
    ):
        _fail("Invalid Excel shared-string entry structure.")

    characters = 0
    runs = 0
    plain_seen = False

    for child in element:

        if child.tag == PREFIX + "t":

            if plain_seen or runs:
                _fail("Invalid Excel shared-string entry structure.")

            plain_seen = True
            characters += _text_length(child)

        elif child.tag == PREFIX + "r":

            runs += 1

            if runs > CLIENT_SHARED_MAX_RUNS:
                _fail("Excel shared-string rich-text run limit exceeded.")

            characters += _run_length(child)

        else:

            _fail("Unsupported Excel shared-string structure.")

        if characters > CLIENT_SHARED_MAX_STRING_CHARS:
            _fail("Excel shared-string length limit exceeded.")

    return characters


def validate_client_xlsx_shared_strings(payload):
    """Validate one shared-string table without retaining string values.

    Returned lengths are conservative character counts before any
    OpenPyXL escape-marker removal. The caller must separately validate
    worksheet indexes and total expanded worksheet text.
    """

    if not isinstance(payload, bytes) or not payload:
        _fail("Invalid Excel shared-string document.")

    if len(payload) > CLIENT_SHARED_MAX_BYTES:
        _fail("Excel shared-string document size limit exceeded.")

    try:

        validate_client_xml_document(
            io.BytesIO(payload)
        )

    except ClientXlsxXmlError as exc:

        raise ClientXlsxSharedStringError(
            str(exc)
        ) from None

    lengths = []
    total_characters = 0

    declared_count = None
    declared_unique_count = None

    root = None
    depth = 0
    entry_elements = 0
    pending_entry = None

    def finish_entry(element):

        nonlocal total_characters

        if len(lengths) >= CLIENT_SHARED_MAX_ENTRIES:
            _fail("Excel shared-string entry limit exceeded.")

        length = _entry_length(element)

        total_characters += length

        if total_characters > CLIENT_SHARED_MAX_TOTAL_CHARS:
            _fail("Excel shared-string character budget exceeded.")

        lengths.append(length)

        root.remove(element)
        element.clear()

    try:

        events = ElementTree.iterparse(
            io.BytesIO(payload),
            events=("start", "end"),
        )

        for event, element in events:

            if event == "start":

                depth += 1

                if depth == 1:

                    root = element

                    if root.tag != PREFIX + "sst":
                        _fail("Invalid Excel shared-string document root.")

                    if set(root.attrib) - {
                        "count", "uniqueCount"
                    }:
                        _fail("Invalid Excel shared-string document structure.")

                    declared_count = _declared_count(
                        root.get("count"),
                        CLIENT_SHARED_MAX_DECLARED_REFERENCES,
                    )

                    declared_unique_count = _declared_count(
                        root.get("uniqueCount"),
                        CLIENT_SHARED_MAX_ENTRIES,
                    )

                elif depth == 2:

                    if pending_entry is not None:

                        finish_entry(pending_entry)
                        pending_entry = None

                    if element.tag != PREFIX + "si":
                        _fail("Invalid Excel shared-string entry structure.")

                    if len(lengths) >= CLIENT_SHARED_MAX_ENTRIES:
                        _fail("Excel shared-string entry limit exceeded.")

                    entry_elements = 1

                else:

                    entry_elements += 1

                    if element.tag == PREFIX + "si":
                        _fail("Invalid Excel shared-string entry structure.")

                    if entry_elements > CLIENT_SHARED_MAX_ENTRY_ELEMENTS:
                        _fail("Excel shared-string entry element limit exceeded.")

            else:

                if depth == 2:

                    # Wait for the following sibling or root end so
                    # that trailing text is available for validation.
                    pending_entry = element

                elif depth == 1:

                    if pending_entry is not None:

                        finish_entry(pending_entry)
                        pending_entry = None

                    if (root.text or "").strip():
                        _fail("Invalid Excel shared-string document structure.")

                depth -= 1

    except ClientXlsxSharedStringError:
        raise

    except (
        ElementTree.ParseError,
        UnicodeError,
        LookupError,
        OSError,
        ValueError,
        TypeError,
    ):

        raise ClientXlsxSharedStringError(
            "Invalid Excel shared-string document."
        ) from None

    if root is None or depth != 0:
        _fail("Invalid Excel shared-string document.")

    actual_entries = len(lengths)

    if (
        declared_unique_count is not None
        and declared_unique_count != actual_entries
    ):
        _fail("Excel shared-string unique count mismatch.")

    if (
        declared_count is not None
        and declared_count < actual_entries
    ):
        _fail("Excel shared-string total count mismatch.")

    return {
        "entries": actual_entries,
        "characters": total_characters,
        "max_string_length": max(lengths, default=0),
        "string_lengths": tuple(lengths),
        "declared_count": declared_count,
        "declared_unique_count": declared_unique_count,
    }
