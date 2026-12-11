"""Standalone semantic content-types validation for Client XLSX."""

import io
import re

from xml.etree import ElementTree

from .client_xlsx_xml import (
    ClientXlsxXmlError,
    validate_client_xml_document,
)


CLIENT_MANIFEST_MAX_BYTES = 256 * 1024
CLIENT_MANIFEST_MAX_DECLARATIONS = 1024
CLIENT_MANIFEST_MAX_PARTS = 512

MANIFEST_NAME = "[Content_Types].xml"

CONTENT_TYPES_NS = (
    "http://schemas.openxmlformats.org/package/2006/content-types"
)

SPREADSHEET_TYPE_PREFIX = (
    "application/vnd.openxmlformats-officedocument.spreadsheetml."
)

WORKBOOK_TYPE = (
    SPREADSHEET_TYPE_PREFIX + "sheet.main+xml"
)

SHARED_STRINGS_TYPE = (
    SPREADSHEET_TYPE_PREFIX + "sharedStrings+xml"
)

RELATIONSHIP_TYPE = (
    "application/vnd.openxmlformats-package.relationships+xml"
)

DEFAULT_XML_TYPES = {
    "application/xml",
    "text/xml",
    RELATIONSHIP_TYPE,
}

UNSUPPORTED_TYPE_MARKERS = (
    "macroenabled",
    "template.main",
    "vbaproject",
    "activex",
    "oleobject",
)

EXTENSION_PATTERN = re.compile(
    r"[A-Za-z0-9][A-Za-z0-9_-]{0,31}"
)

CONTENT_TYPE_PATTERN = re.compile(
    r"[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]*/"
    r"[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]*"
)


class ClientXlsxManifestError(ValueError):
    """Safe manifest validation error."""


def _valid_part_name(name):

    if not isinstance(name, str):
        return False

    if not name or len(name) > 1024:
        return False

    if name.startswith("/") or name.endswith("/"):
        return False

    if any(
        char in name
        for char in ("%", "?", "#", ":", chr(92))
    ):
        return False

    if any(
        char.isspace()
        or ord(char) < 32
        or ord(char) == 127
        for char in name
    ):
        return False

    return all(
        part not in ("", ".", "..")
        for part in name.split("/")
    )


def _validate_content_type(value):

    if (
        not isinstance(value, str)
        or len(value) > 256
        or CONTENT_TYPE_PATTERN.fullmatch(value) is None
    ):
        raise ClientXlsxManifestError(
            "Invalid Excel manifest content type."
        )

    folded = value.casefold()

    if any(
        marker in folded
        for marker in UNSUPPORTED_TYPE_MARKERS
    ):
        raise ClientXlsxManifestError(
            "Unsupported Excel manifest content type."
        )

    if not (
        folded in {"application/xml", "text/xml"}
        or folded.endswith("+xml")
    ):
        raise ClientXlsxManifestError(
            "Unsupported Excel manifest content type."
        )

    if (
        folded == WORKBOOK_TYPE.casefold()
        and value != WORKBOOK_TYPE
    ) or (
        folded == SHARED_STRINGS_TYPE.casefold()
        and value != SHARED_STRINGS_TYPE
    ):
        raise ClientXlsxManifestError(
            "Invalid Excel manifest content type."
        )


def validate_client_xlsx_manifest(payload, member_names):
    """Validate manifest semantics against validated archive part names.

    The caller must supply the complete set of non-directory member
    names from an independently validated immutable ZIP archive.

    This function does not resolve workbook relationships or load
    an Excel workbook.
    """

    def fail(message):
        raise ClientXlsxManifestError(message)

    if not isinstance(payload, bytes) or not payload:
        fail("Invalid Excel manifest document.")

    if len(payload) > CLIENT_MANIFEST_MAX_BYTES:
        fail("Excel manifest size limit exceeded.")

    if (
        not isinstance(member_names, (set, frozenset))
        or len(member_names) > CLIENT_MANIFEST_MAX_PARTS
        or MANIFEST_NAME not in member_names
    ):
        fail("Invalid Excel manifest member inventory.")

    if any(
        not _valid_part_name(name)
        for name in member_names
    ):
        fail("Invalid Excel manifest member inventory.")

    if len({
        name.casefold()
        for name in member_names
    }) != len(member_names):
        fail("Invalid Excel manifest member inventory.")

    try:

        validate_client_xml_document(
            io.BytesIO(payload),
            remaining_elements=(
                CLIENT_MANIFEST_MAX_DECLARATIONS + 1
            ),
        )

    except ClientXlsxXmlError as exc:

        if str(exc) == (
            "Excel package XML element budget exceeded."
        ):
            fail("Excel manifest declaration limit exceeded.")

        raise ClientXlsxManifestError(str(exc)) from None

    try:

        root = ElementTree.fromstring(payload)

    except (
        ElementTree.ParseError,
        UnicodeError,
        LookupError,
        ValueError,
    ):
        fail("Invalid Excel manifest document.")

    expected_root = (
        "{" + CONTENT_TYPES_NS + "}Types"
    )

    default_tag = (
        "{" + CONTENT_TYPES_NS + "}Default"
    )

    override_tag = (
        "{" + CONTENT_TYPES_NS + "}Override"
    )

    if (
        root.tag != expected_root
        or root.attrib
        or (root.text or "").strip()
    ):
        fail("Invalid Excel manifest structure.")

    if len(root) > CLIENT_MANIFEST_MAX_DECLARATIONS:
        fail("Excel manifest declaration limit exceeded.")

    defaults = {}
    overrides = {}

    override_identities = set()

    workbook_parts = []
    shared_string_parts = []

    for element in root:

        if (
            len(element)
            or (element.text or "").strip()
            or (element.tail or "").strip()
        ):
            fail("Invalid Excel manifest structure.")

        if element.tag == default_tag:

            if set(element.attrib) != {
                "Extension", "ContentType"
            }:
                fail("Invalid Excel manifest structure.")

            extension = element.attrib["Extension"]
            content_type = element.attrib["ContentType"]

            if EXTENSION_PATTERN.fullmatch(extension) is None:
                fail("Invalid Excel manifest extension.")

            identity = extension.casefold()

            if identity in defaults:
                fail("Duplicate Excel manifest default.")

            _validate_content_type(content_type)

            if content_type not in DEFAULT_XML_TYPES:
                if not (
                    identity == "xml"
                    and content_type == WORKBOOK_TYPE
                ):
                    fail("Unsupported Excel manifest default type.")

            if (
                identity == "rels"
            ) != (
                content_type == RELATIONSHIP_TYPE
            ):
                fail("Invalid Excel manifest relationship type.")

            defaults[identity] = content_type

        elif element.tag == override_tag:

            if set(element.attrib) != {
                "PartName", "ContentType"
            }:
                fail("Invalid Excel manifest structure.")

            part = element.attrib["PartName"]
            content_type = element.attrib["ContentType"]

            if (
                not part.startswith("/")
                or not _valid_part_name(part[1:])
            ):
                fail("Invalid Excel manifest part name.")

            name = part[1:]
            identity = name.casefold()

            if identity in override_identities:
                fail("Duplicate Excel manifest override.")

            if name == MANIFEST_NAME or name not in member_names:
                fail("Excel manifest override target missing.")

            _validate_content_type(content_type)

            override_identities.add(identity)
            overrides[name] = content_type

            if content_type == WORKBOOK_TYPE:
                workbook_parts.append(name)

            elif content_type == SHARED_STRINGS_TYPE:
                shared_string_parts.append(name)

        else:
            fail("Invalid Excel manifest structure.")

    if not defaults:
        fail("Excel manifest default declarations missing.")

    effective_types = {}

    for name in sorted(member_names):

        if name == MANIFEST_NAME:
            continue

        if name in overrides:

            content_type = overrides[name]

        else:

            filename = name.rsplit("/", 1)[-1]
            stem, separator, extension = filename.rpartition(".")

            content_type = (
                defaults.get(extension.casefold())
                if separator and extension
                else None
            )

        if content_type is None:
            fail("Excel manifest member declaration missing.")

        if name.casefold().endswith(".rels") and (
            content_type != RELATIONSHIP_TYPE
        ):
            fail("Invalid Excel manifest relationship type.")

        effective_types[name] = content_type

    workbook_parts = [
        name for name, kind in effective_types.items()
        if kind == WORKBOOK_TYPE
    ]

    shared_string_parts = [
        name for name, kind in effective_types.items()
        if kind == SHARED_STRINGS_TYPE
    ]

    if len(workbook_parts) != 1:
        fail("Excel manifest requires one XLSX workbook.")

    if (
        defaults.get("xml") == WORKBOOK_TYPE
        and workbook_parts[0] != "xl/workbook.xml"
    ):
        fail("Invalid Excel workbook declaration.")

    if len(shared_string_parts) > 1:
        fail("Duplicate Excel shared-string declaration.")

    return {
        "workbook_part": workbook_parts[0],
        "shared_strings_part": (
            shared_string_parts[0]
            if shared_string_parts
            else None
        ),
        "defaults": defaults,
        "overrides": overrides,
        "effective_types": effective_types,
        "declarations": len(root),
    }
