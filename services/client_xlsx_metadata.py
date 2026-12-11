"""Standalone fixed-part metadata protection for Client XLSX."""

import io
import re

from xml.etree import ElementTree

from .client_xlsx_xml import (
    ClientXlsxXmlError,
    validate_client_xml_document,
)


CORE_NS = (
    "http://schemas.openxmlformats.org/"
    "package/2006/metadata/core-properties"
)

EXTENDED_NS = (
    "http://schemas.openxmlformats.org/"
    "officeDocument/2006/extended-properties"
)

CUSTOM_NS = (
    "http://schemas.openxmlformats.org/"
    "officeDocument/2006/custom-properties"
)

VARIANT_NS = (
    "http://schemas.openxmlformats.org/"
    "officeDocument/2006/docPropsVTypes"
)

THEME_NS = (
    "http://schemas.openxmlformats.org/"
    "drawingml/2006/main"
)

CORE_PART = "docProps/core.xml"
EXTENDED_PART = "docProps/app.xml"
CUSTOM_PART = "docProps/custom.xml"
THEME_PART = "xl/theme/theme1.xml"

CLIENT_METADATA_MAX_ATTRIBUTE_CHARS = 4096
CLIENT_METADATA_MAX_ELEMENT_TEXT = 8192
CLIENT_METADATA_MAX_CUSTOM_PROPERTIES = 128
CLIENT_METADATA_MAX_PROPERTY_NAME = 255
CLIENT_METADATA_MAX_CUSTOM_VALUE = 4096

PART_LIMITS = {
    CORE_PART: (
        "{" + CORE_NS + "}coreProperties",
        64 * 1024,
        128,
        32 * 1024,
    ),
    EXTENDED_PART: (
        "{" + EXTENDED_NS + "}Properties",
        256 * 1024,
        4096,
        128 * 1024,
    ),
    CUSTOM_PART: (
        "{" + CUSTOM_NS + "}Properties",
        128 * 1024,
        512,
        64 * 1024,
    ),
    THEME_PART: (
        "{" + THEME_NS + "}theme",
        256 * 1024,
        4096,
        128 * 1024,
    ),
}

CUSTOM_VALUE_TYPES = {
    "{" + VARIANT_NS + "}" + name
    for name in (
        "lpwstr",
        "i4",
        "r8",
        "bool",
        "filetime",
    )
}

PROPERTY_ID_PATTERN = re.compile(
    r"[1-9][0-9]{0,9}"
)

PROPERTY_FORMAT_PATTERN = re.compile(
    r"[{][0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-"
    r"[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-"
    r"[0-9A-Fa-f]{12}[}]"
)


class ClientXlsxMetadataError(ValueError):
    """Safe fixed-part metadata validation error."""


def _fail(message):
    raise ClientXlsxMetadataError(message)


def _validate_common_structure(root):

    for element in root.iter():

        if len(element.text or "") > CLIENT_METADATA_MAX_ELEMENT_TEXT:
            _fail("Excel metadata text limit exceeded.")

        if len(element.tail or "") > CLIENT_METADATA_MAX_ELEMENT_TEXT:
            _fail("Excel metadata text limit exceeded.")

        for value in element.attrib.values():

            if len(value) > CLIENT_METADATA_MAX_ATTRIBUTE_CHARS:
                _fail("Excel metadata attribute limit exceeded.")


def _validate_core_properties(root):

    if root.attrib or (root.text or "").strip():
        _fail("Invalid Excel core properties structure.")

    permitted_namespaces = (
        "{" + CORE_NS + "}",
        "{http://purl.org/dc/elements/1.1/}",
        "{http://purl.org/dc/terms/}",
    )

    seen = set()

    for child in root:

        if (
            not child.tag.startswith(permitted_namespaces)
            or child.tag in seen
            or len(child)
            or (child.tail or "").strip()
        ):
            _fail("Invalid Excel core properties structure.")

        seen.add(child.tag)

    return len(root)


def _validate_custom_properties(root):

    if root.attrib or (root.text or "").strip():
        _fail("Invalid Excel custom properties structure.")

    if len(root) > CLIENT_METADATA_MAX_CUSTOM_PROPERTIES:
        _fail("Excel custom property count limit exceeded.")

    names = set()
    identifiers = set()

    for item in root:

        if (
            item.tag != "{" + CUSTOM_NS + "}property"
            or set(item.attrib) != {"fmtid", "pid", "name"}
            or (item.text or "").strip()
            or (item.tail or "").strip()
            or len(item) != 1
        ):
            _fail("Invalid Excel custom property structure.")

        name = item.get("name")

        if (
            not name
            or not name.strip()
            or len(name) > CLIENT_METADATA_MAX_PROPERTY_NAME
        ):
            _fail("Invalid Excel custom property name.")

        folded = name.casefold()

        if folded in names:
            _fail("Duplicate Excel custom property name.")

        names.add(folded)

        identifier = item.get("pid")

        if PROPERTY_ID_PATTERN.fullmatch(identifier) is None:
            _fail("Invalid Excel custom property identifier.")

        identifier = int(identifier)

        if not 2 <= identifier <= 2_147_483_647:
            _fail("Invalid Excel custom property identifier.")

        if identifier in identifiers:
            _fail("Duplicate Excel custom property identifier.")

        identifiers.add(identifier)

        if PROPERTY_FORMAT_PATTERN.fullmatch(
            item.get("fmtid")
        ) is None:

            _fail("Invalid Excel custom property format identifier.")

        value = item[0]

        if (
            value.tag not in CUSTOM_VALUE_TYPES
            or value.attrib
            or len(value)
            or (value.tail or "").strip()
        ):
            _fail("Unsupported Excel custom property value.")

        if len(value.text or "") > CLIENT_METADATA_MAX_CUSTOM_VALUE:
            _fail("Excel custom property value limit exceeded.")

    return len(root)


def validate_client_xlsx_metadata(payload, part_name):
    """Return bounded metadata statistics without retaining values.

    This validates fixed-part roots, resource limits, and selected
    structural constraints. It is not a complete OOXML schema or
    custom-property scalar-value validator.
    """

    if not isinstance(part_name, str) or part_name not in PART_LIMITS:
        _fail("Unsupported Excel metadata part.")

    if not isinstance(payload, bytes) or not payload:
        _fail("Invalid Excel metadata document.")

    expected_root, max_bytes, max_elements, max_chars = (
        PART_LIMITS[part_name]
    )

    if len(payload) > max_bytes:
        _fail("Excel metadata document size limit exceeded.")

    try:

        stats = validate_client_xml_document(
            io.BytesIO(payload),
            remaining_elements=max_elements,
            remaining_characters=max_chars,
        )

    except ClientXlsxXmlError as exc:

        if str(exc) == "Excel package XML element budget exceeded.":
            _fail("Excel metadata element limit exceeded.")

        if str(exc) == "Excel package XML character budget exceeded.":
            _fail("Excel metadata character budget exceeded.")

        raise ClientXlsxMetadataError(str(exc)) from None

    try:

        root = ElementTree.fromstring(payload)

    except (
        ElementTree.ParseError,
        ValueError,
        TypeError,
        LookupError,
    ):

        raise ClientXlsxMetadataError(
            "Invalid Excel metadata document."
        ) from None

    if root.tag != expected_root:
        _fail("Invalid Excel metadata document root.")

    _validate_common_structure(root)

    property_count = None

    if part_name == CORE_PART:

        property_count = _validate_core_properties(root)

    elif part_name == CUSTOM_PART:

        property_count = _validate_custom_properties(root)

    return {
        "bytes": len(payload),
        "elements": stats["elements"],
        "characters": stats["characters"],
        "direct_children": len(root),
        "property_count": property_count,
    }
