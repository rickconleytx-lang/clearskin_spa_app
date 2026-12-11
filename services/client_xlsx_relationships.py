"""Standalone relationship document protection for Client XLSX."""

import io
import posixpath
import re

from urllib.parse import urlsplit
from xml.etree import ElementTree

from .client_xlsx_manifest import (
    RELATIONSHIP_TYPE,
    SHARED_STRINGS_TYPE,
    SPREADSHEET_TYPE_PREFIX,
    WORKBOOK_TYPE,
    _valid_part_name,
)

from .client_xlsx_xml import (
    ClientXlsxXmlError,
    validate_client_xml_document,
)


CLIENT_RELATIONSHIP_MAX_BYTES = 256 * 1024
CLIENT_RELATIONSHIP_MAX_DECLARATIONS = 512
CLIENT_RELATIONSHIP_MAX_TARGET_CHARS = 2048

ROOT_RELATIONSHIPS = "_rels/.rels"

PACKAGE_REL_NS = (
    "http://schemas.openxmlformats.org/package/2006/relationships"
)

OFFICE_REL_NS = (
    "http://schemas.openxmlformats.org/"
    "officeDocument/2006/relationships/"
)

OFFICE_CONTENT_PREFIX = (
    "application/vnd.openxmlformats-officedocument."
)

WORKSHEET_TYPE = (
    SPREADSHEET_TYPE_PREFIX + "worksheet+xml"
)

STYLES_TYPE = (
    SPREADSHEET_TYPE_PREFIX + "styles+xml"
)

THEME_TYPE = (
    OFFICE_CONTENT_PREFIX + "theme+xml"
)

CORE_PROPERTIES_TYPE = (
    "application/vnd.openxmlformats-package.core-properties+xml"
)

EXTENDED_PROPERTIES_TYPE = (
    OFFICE_CONTENT_PREFIX + "extended-properties+xml"
)

CUSTOM_PROPERTIES_TYPE = (
    OFFICE_CONTENT_PREFIX + "custom-properties+xml"
)

OFFICE_DOCUMENT_REL = OFFICE_REL_NS + "officeDocument"
WORKSHEET_REL = OFFICE_REL_NS + "worksheet"
STYLES_REL = OFFICE_REL_NS + "styles"
THEME_REL = OFFICE_REL_NS + "theme"
SHARED_STRINGS_REL = OFFICE_REL_NS + "sharedStrings"
HYPERLINK_REL = OFFICE_REL_NS + "hyperlink"

CORE_PROPERTIES_REL = (
    PACKAGE_REL_NS + "/metadata/core-properties"
)

EXTENDED_PROPERTIES_REL = (
    OFFICE_REL_NS + "extended-properties"
)

CUSTOM_PROPERTIES_REL = (
    OFFICE_REL_NS + "custom-properties"
)

ROOT_INTERNAL_TYPES = {
    OFFICE_DOCUMENT_REL: WORKBOOK_TYPE,
    CORE_PROPERTIES_REL: CORE_PROPERTIES_TYPE,
    EXTENDED_PROPERTIES_REL: EXTENDED_PROPERTIES_TYPE,
    CUSTOM_PROPERTIES_REL: CUSTOM_PROPERTIES_TYPE,
}

WORKBOOK_INTERNAL_TYPES = {
    WORKSHEET_REL: WORKSHEET_TYPE,
    STYLES_REL: STYLES_TYPE,
    THEME_REL: THEME_TYPE,
    SHARED_STRINGS_REL: SHARED_STRINGS_TYPE,
}

IDENTIFIER_PATTERN = re.compile(
    r"[A-Za-z_][A-Za-z0-9_.-]{0,127}"
)


class ClientXlsxRelationshipError(ValueError):
    """Safe relationship validation error."""


def _fail(message):
    raise ClientXlsxRelationshipError(message)


def relationship_part_name(source):

    if source is None:
        return ROOT_RELATIONSHIPS

    if not _valid_part_name(source):
        _fail("Invalid Excel relationship source.")

    folder, filename = posixpath.split(source)

    return posixpath.join(
        folder,
        "_rels",
        filename + ".rels",
    )


def _source_part(relationship_part):

    if relationship_part == ROOT_RELATIONSHIPS:
        return None

    if not _valid_part_name(relationship_part):
        _fail("Invalid Excel relationship source.")

    folder, filename = posixpath.split(
        relationship_part
    )

    parent, relationship_folder = posixpath.split(folder)

    if (
        relationship_folder != "_rels"
        or not filename.endswith(".rels")
        or len(filename) <= 5
    ):
        _fail("Invalid Excel relationship source.")

    source = posixpath.join(
        parent,
        filename[:-5],
    )

    if (
        not _valid_part_name(source)
        or relationship_part_name(source)
        != relationship_part
    ):
        _fail("Invalid Excel relationship source.")

    return source


def _resolve_internal_target(source, target):

    if (
        not isinstance(target, str)
        or not target
        or len(target) > CLIENT_RELATIONSHIP_MAX_TARGET_CHARS
    ):
        _fail("Invalid Excel relationship target.")

    if any(
        character in target
        for character in ("%", "?", "#", ":", chr(92))
    ):
        _fail("Invalid Excel relationship target.")

    if any(
        character.isspace()
        or ord(character) < 32
        or ord(character) == 127
        for character in target
    ):
        _fail("Invalid Excel relationship target.")

    if target.startswith("/"):

        resolved = target[1:]

        if not _valid_part_name(resolved):
            _fail("Invalid Excel relationship target.")

        return resolved

    if source is None:
        parts = []
    else:
        parts = posixpath.dirname(source).split("/")
        parts = [part for part in parts if part]

    for component in target.split("/"):

        if component in ("", "."):
            _fail("Invalid Excel relationship target.")

        if component == "..":

            if not parts:
                _fail("Invalid Excel relationship target.")

            parts.pop()

        else:

            parts.append(component)

    resolved = "/".join(parts)

    if not _valid_part_name(resolved):
        _fail("Invalid Excel relationship target.")

    return resolved


def _validate_hyperlink(target):

    if (
        not isinstance(target, str)
        or not target
        or len(target) > CLIENT_RELATIONSHIP_MAX_TARGET_CHARS
    ):
        _fail("Invalid Excel hyperlink target.")

    if any(
        character.isspace()
        or ord(character) < 32
        or ord(character) == 127
        or character == chr(92)
        for character in target
    ):
        _fail("Invalid Excel hyperlink target.")

    try:

        parsed = urlsplit(target)

        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.netloc
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or "%" in parsed.netloc
        ):
            _fail("Invalid Excel hyperlink target.")

        # Accessing port checks malformed port declarations.
        port = parsed.port

        if port is not None and not 1 <= port <= 65535:
            _fail("Invalid Excel hyperlink target.")

    except ClientXlsxRelationshipError:
        raise

    except ValueError:
        _fail("Invalid Excel hyperlink target.")


def validate_client_xlsx_relationship_document(
    payload,
    relationship_part,
    manifest,
):
    """Validate one relationship document against a validated manifest.

    The caller must supply the manifest inventory from the same
    independently validated immutable workbook package.

    No targets are opened, fetched or extracted by this function.
    """

    if not isinstance(payload, bytes) or not payload:
        _fail("Invalid Excel relationship document.")

    if len(payload) > CLIENT_RELATIONSHIP_MAX_BYTES:
        _fail("Excel relationship document size limit exceeded.")

    effective_types = manifest["effective_types"]
    workbook_part = manifest["workbook_part"]

    source = _source_part(relationship_part)

    if (
        effective_types.get(relationship_part)
        != RELATIONSHIP_TYPE
    ):
        _fail("Invalid Excel relationship content type.")

    if source is None:

        role = "root"
        permitted_internal = ROOT_INTERNAL_TYPES

    elif source == workbook_part:

        if effective_types.get(source) != WORKBOOK_TYPE:
            _fail("Invalid Excel relationship source.")

        role = "workbook"
        permitted_internal = WORKBOOK_INTERNAL_TYPES

    elif effective_types.get(source) == WORKSHEET_TYPE:

        role = "worksheet"
        permitted_internal = {}

    else:

        _fail("Unsupported Excel relationship source.")

    try:

        validate_client_xml_document(
            io.BytesIO(payload),
            remaining_elements=(
                CLIENT_RELATIONSHIP_MAX_DECLARATIONS + 1
            ),
        )

    except ClientXlsxXmlError as exc:

        if str(exc) == (
            "Excel package XML element budget exceeded."
        ):
            _fail("Excel relationship declaration limit exceeded.")

        raise ClientXlsxRelationshipError(
            str(exc)
        ) from None

    try:

        root = ElementTree.fromstring(payload)

    except (
        ElementTree.ParseError,
        UnicodeError,
        LookupError,
        ValueError,
    ):
        _fail("Invalid Excel relationship document.")

    root_tag = "{" + PACKAGE_REL_NS + "}Relationships"
    child_tag = "{" + PACKAGE_REL_NS + "}Relationship"

    if (
        root.tag != root_tag
        or root.attrib
        or (root.text or "").strip()
    ):
        _fail("Invalid Excel relationship structure.")

    if len(root) > CLIENT_RELATIONSHIP_MAX_DECLARATIONS:
        _fail("Excel relationship declaration limit exceeded.")

    relationships = {}
    internal_targets = set()
    internal_type_counts = {}

    external_count = 0

    for element in root:

        attributes = set(element.attrib)

        if (
            element.tag != child_tag
            or len(element)
            or (element.text or "").strip()
            or (element.tail or "").strip()
            or attributes not in (
                {"Id", "Type", "Target"},
                {"Id", "Type", "Target", "TargetMode"},
            )
        ):
            _fail("Invalid Excel relationship structure.")

        identifier = element.attrib["Id"]
        kind = element.attrib["Type"]
        target = element.attrib["Target"]

        mode = element.attrib.get(
            "TargetMode", "Internal"
        )

        if IDENTIFIER_PATTERN.fullmatch(identifier) is None:
            _fail("Invalid Excel relationship identifier.")

        if identifier in relationships:
            _fail("Duplicate Excel relationship identifier.")

        if mode not in {"Internal", "External"}:
            _fail("Invalid Excel relationship target mode.")

        if mode == "External":

            if role != "worksheet" or kind != HYPERLINK_REL:
                _fail("Unsupported Excel external relationship.")

            _validate_hyperlink(target)

            external_count += 1

            # Deliberately discard external destination details.
            relationships[identifier] = {
                "type": kind,
                "mode": mode,
                "target": None,
            }

            continue

        expected_type = permitted_internal.get(kind)

        if expected_type is None:
            _fail("Unsupported Excel relationship type.")

        resolved = _resolve_internal_target(
            source,
            target,
        )

        if resolved not in effective_types:
            _fail("Excel relationship target missing.")

        if effective_types[resolved] != expected_type:
            _fail("Excel relationship target content type mismatch.")

        if resolved == source or resolved in internal_targets:
            _fail("Duplicate Excel relationship target.")

        if (
            kind == OFFICE_DOCUMENT_REL
            and resolved != workbook_part
        ):
            _fail("Excel workbook relationship mismatch.")

        if (
            kind == SHARED_STRINGS_REL
            and resolved != manifest["shared_strings_part"]
        ):
            _fail("Excel shared-string relationship mismatch.")

        internal_targets.add(resolved)

        internal_type_counts[kind] = (
            internal_type_counts.get(kind, 0) + 1
        )

        if (
            kind != WORKSHEET_REL
            and internal_type_counts[kind] > 1
        ):
            _fail("Duplicate Excel singleton relationship.")

        relationships[identifier] = {
            "type": kind,
            "mode": mode,
            "target": resolved,
        }

    if role == "root":

        if internal_type_counts.get(OFFICE_DOCUMENT_REL, 0) != 1:
            _fail("Excel package workbook relationship missing.")

    if role == "workbook":

        if not internal_type_counts.get(WORKSHEET_REL):
            _fail("Excel workbook worksheet relationship missing.")

        expected_shared = (
            1 if manifest["shared_strings_part"] else 0
        )

        if (
            internal_type_counts.get(SHARED_STRINGS_REL, 0)
            != expected_shared
        ):
            _fail("Excel shared-string relationship mismatch.")

    return {
        "source": source,
        "role": role,
        "relationships": relationships,
        "declarations": len(relationships),
        "external_hyperlinks": external_count,
    }
