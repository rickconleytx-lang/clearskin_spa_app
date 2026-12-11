"""Standalone Client XLSX stylesheet resource protection."""

import io
import re

from xml.etree import ElementTree

from .client_xlsx_xml import (
    ClientXlsxXmlError,
    validate_client_xml_document,
)


CLIENT_STYLE_MAX_BYTES = 1024 * 1024
CLIENT_STYLE_MAX_ELEMENTS = 16_384
CLIENT_STYLE_MAX_ENTRY_ELEMENTS = 256
CLIENT_STYLE_MAX_FORMAT_CHARS = 512
CLIENT_STYLE_MAX_ATTRIBUTE_CHARS = 512
CLIENT_STYLE_MAX_COLOR_ENTRIES = 256

SHEET_NS = (
    "http://schemas.openxmlformats.org/"
    "spreadsheetml/2006/main"
)

PREFIX = "{" + SHEET_NS + "}"

UNSIGNED_PATTERN = re.compile(
    r"(?:0|[1-9][0-9]{0,9})"
)

COLLECTION_LIMITS = {
    "numFmts": ("numFmt", 256),
    "fonts": ("font", 256),
    "fills": ("fill", 256),
    "borders": ("border", 256),
    "cellStyleXfs": ("xf", 256),
    "cellXfs": ("xf", 1024),
    "cellStyles": ("cellStyle", 256),
    "dxfs": ("dxf", 256),
}

REQUIRED_COLLECTIONS = {
    "fonts",
    "fills",
    "borders",
    "cellStyleXfs",
    "cellXfs",
}


class ClientXlsxStyleError(ValueError):
    """Safe stylesheet validation error."""



def _ignore_supported_style_annotations(root):
    """Ignore bounded, informational Office style annotations."""

    prefix = (
        "{http://schemas.openxmlformats.org/"
        "spreadsheetml/2006/main}"
    )

    supported = {
        "{eb79def2-80b8-43e5-95bd-54cbddf9020c}": (
            "{http://schemas.microsoft.com/office/"
            "spreadsheetml/2009/9/main}slicerStyles",
            "defaultSlicerStyle",
        ),
        "{9260a510-f301-46a8-8635-f512d64be5f5}": (
            "{http://schemas.microsoft.com/office/"
            "spreadsheetml/2010/11/main}timelineStyles",
            "defaultTimelineStyle",
        ),
    }

    extensions = root.findall(prefix + "extLst")

    if not extensions:
        return

    if len(extensions) != 1:
        _fail("Duplicate Excel stylesheet extension collection.")

    collection = extensions[0]

    if collection.attrib or not 1 <= len(collection) <= 2:
        _fail("Unsupported Excel stylesheet extension.")

    seen = set()

    for element in collection.iter():
        if (element.text or "").strip() or (element.tail or "").strip():
            _fail("Invalid Excel stylesheet extension structure.")

    for entry in collection:
        if (
            entry.tag != prefix + "ext"
            or set(entry.attrib) != {"uri"}
            or len(entry) != 1
        ):
            _fail("Unsupported Excel stylesheet extension.")

        identity = entry.attrib["uri"].casefold()

        if identity not in supported or identity in seen:
            _fail("Unsupported Excel stylesheet extension.")

        seen.add(identity)
        expected_tag, expected_attribute = supported[identity]
        annotation = entry[0]

        if (
            annotation.tag != expected_tag
            or len(annotation)
            or set(annotation.attrib) != {expected_attribute}
            or not 1 <= len(
                annotation.attrib[expected_attribute]
            ) <= 255
        ):
            _fail("Unsupported Excel stylesheet extension.")

    # Remove only the recognized informational annotations from
    # the validator's parsed tree. The original file is unchanged.
    root.remove(collection)


def _fail(message):
    raise ClientXlsxStyleError(message)


def _unsigned(value, maximum, message):

    if (
        not isinstance(value, str)
        or UNSIGNED_PATTERN.fullmatch(value) is None
    ):
        _fail(message)

    number = int(value)

    if number > maximum:
        _fail(message)

    return number


def _validate_count(element, maximum):

    actual = len(element)

    if actual > maximum:
        _fail("Excel stylesheet collection limit exceeded.")

    declaration = element.get("count")

    if declaration is not None:

        declared = _unsigned(
            declaration,
            maximum,
            "Invalid Excel stylesheet count declaration.",
        )

        if declared != actual:
            _fail("Excel stylesheet collection count mismatch.")

    return actual


def _validate_entry_size(element):

    elements = sum(1 for _ in element.iter())

    if elements > CLIENT_STYLE_MAX_ENTRY_ELEMENTS:
        _fail("Excel stylesheet entry element limit exceeded.")


def _validate_common_structure(root):

    for element in root.iter():

        if not element.tag.startswith(PREFIX):
            _fail("Invalid Excel stylesheet namespace.")

        if element.tag == PREFIX + "extLst":
            _fail("Unsupported Excel stylesheet extension.")

        if (
            (element.text or "").strip()
            or (element.tail or "").strip()
        ):
            _fail("Invalid Excel stylesheet text structure.")

        for name, value in element.attrib.items():

            if name.startswith("{"):
                _fail("Unsupported Excel stylesheet attribute.")

            if len(value) > CLIENT_STYLE_MAX_ATTRIBUTE_CHARS:
                _fail("Excel stylesheet attribute limit exceeded.")


def _validate_collection(element, child_name, maximum):

    if set(element.attrib) - {"count"}:
        _fail("Invalid Excel stylesheet collection structure.")

    actual = _validate_count(element, maximum)

    for child in element:

        if child.tag != PREFIX + child_name:
            _fail("Invalid Excel stylesheet collection entry.")

        _validate_entry_size(child)

    return actual


def _validate_custom_formats(collection):

    identifiers = set()

    if collection is None:
        return identifiers

    for item in collection:

        if (
            len(item)
            or set(item.attrib) != {
                "numFmtId", "formatCode"
            }
        ):
            _fail("Invalid Excel custom number format structure.")

        identifier = _unsigned(
            item.get("numFmtId"),
            65_535,
            "Invalid Excel custom number format identifier.",
        )

        if identifier < 164:
            _fail("Invalid Excel custom number format identifier.")

        if identifier in identifiers:
            _fail("Duplicate Excel custom number format identifier.")

        code = item.get("formatCode")

        if not code:
            _fail("Invalid Excel custom number format.")

        if len(code) > CLIENT_STYLE_MAX_FORMAT_CHARS:
            _fail("Excel custom number format length limit exceeded.")

        identifiers.add(identifier)

    return identifiers


def _validate_style_references(
    collection,
    counts,
    custom_formats,
):

    if collection is None:
        return

    reference_types = {
        "fontId": "fonts",
        "fillId": "fills",
        "borderId": "borders",
        "xfId": "cellStyleXfs",
    }

    for item in collection:

        children = set()

        for child in item:

            if (
                child.tag not in {
                    PREFIX + "alignment",
                    PREFIX + "protection",
                }
                or child.tag in children
                or len(child)
            ):
                _fail("Invalid Excel cell style structure.")

            children.add(child.tag)

        for attribute, target in reference_types.items():

            if attribute == "xfId" and attribute not in item.attrib:
                continue

            identifier = _unsigned(
                item.get(attribute, "0"),
                65_535,
                "Invalid Excel stylesheet reference.",
            )

            if identifier >= counts.get(target, 0):
                _fail("Excel stylesheet reference outside collection.")

        format_id = _unsigned(
            item.get("numFmtId", "0"),
            65_535,
            "Invalid Excel number format reference.",
        )

        if format_id >= 164 and format_id not in custom_formats:
            _fail("Excel custom number format reference missing.")


def _validate_named_styles(collection, counts):

    if collection is None:
        return

    names = set()

    for item in collection:

        if len(item):
            _fail("Invalid Excel named style structure.")

        name = item.get("name")

        if (
            not name
            or not name.strip()
            or len(name) > 255
        ):
            _fail("Invalid Excel named style name.")

        folded = name.casefold()

        if folded in names:
            _fail("Duplicate Excel named style name.")

        names.add(folded)

        identifier = _unsigned(
            item.get("xfId"),
            65_535,
            "Invalid Excel stylesheet reference.",
        )

        if identifier >= counts.get("cellStyleXfs", 0):
            _fail("Excel stylesheet reference outside collection.")


def _validate_colors(element):

    if element.attrib:
        _fail("Invalid Excel stylesheet colors structure.")

    permitted = {
        PREFIX + "indexedColors": PREFIX + "rgbColor",
        PREFIX + "mruColors": PREFIX + "color",
    }

    seen = set()
    total = 0

    for collection in element:

        if (
            collection.tag not in permitted
            or collection.tag in seen
            or collection.attrib
        ):
            _fail("Invalid Excel stylesheet colors structure.")

        seen.add(collection.tag)

        total += len(collection)

        if total > CLIENT_STYLE_MAX_COLOR_ENTRIES:
            _fail("Excel stylesheet color limit exceeded.")

        for child in collection:

            if (
                child.tag != permitted[collection.tag]
                or len(child)
            ):
                _fail("Invalid Excel stylesheet colors structure.")

    return total


def validate_client_xlsx_styles(payload):
    """Validate stylesheet resources and primary style references.

    This does not construct OpenPyXL style objects.
    Worksheet style indexes and other workbook metadata must be
    validated separately before loading an untrusted workbook.
    """

    if not isinstance(payload, bytes) or not payload:
        _fail("Invalid Excel stylesheet document.")

    if len(payload) > CLIENT_STYLE_MAX_BYTES:
        _fail("Excel stylesheet document size limit exceeded.")

    try:

        stats = validate_client_xml_document(
            io.BytesIO(payload),
            remaining_elements=CLIENT_STYLE_MAX_ELEMENTS,
        )

    except ClientXlsxXmlError as exc:

        if str(exc) == (
            "Excel package XML element budget exceeded."
        ):
            _fail("Excel stylesheet element limit exceeded.")

        raise ClientXlsxStyleError(str(exc)) from None

    try:

        root = ElementTree.fromstring(payload)

    except (
        ElementTree.ParseError,
        ValueError,
        TypeError,
        LookupError,
    ):

        raise ClientXlsxStyleError(
            "Invalid Excel stylesheet document."
        ) from None

    if root.tag != PREFIX + "styleSheet":
        _fail("Invalid Excel stylesheet document root.")

    ignorable = (
        "{http://schemas.openxmlformats.org/"
        "markup-compatibility/2006}Ignorable"
    )

    if set(root.attrib) - {ignorable}:
        _fail("Unsupported Excel stylesheet root attributes.")

    if ignorable in root.attrib:
        prefixes = root.attrib[ignorable].split()

        if (
            not prefixes
            or len(prefixes) > 16
            or len(root.attrib[ignorable]) > 512
            or any(
                re.fullmatch(
                    r"[A-Za-z_][A-Za-z0-9_.-]{0,63}",
                    prefix
                ) is None
                for prefix in prefixes
            )
        ):
            _fail("Invalid Excel stylesheet compatibility metadata.")

    # The compatibility attribute has already been validated.
    # It is informational and is not needed for style interpretation.
    root.attrib.pop(ignorable, None)

    _ignore_supported_style_annotations(root)


    _validate_common_structure(root)

    collections = {}
    counts = {}

    for child in root:

        name = child.tag[len(PREFIX):]

        if name in collections:
            _fail("Duplicate Excel stylesheet collection.")

        collections[name] = child

        if name in COLLECTION_LIMITS:

            expected_child, limit = COLLECTION_LIMITS[name]

            counts[name] = _validate_collection(
                child,
                expected_child,
                limit,
            )

        elif name == "tableStyles":

            if set(child.attrib) - {
                "count",
                "defaultTableStyle",
                "defaultPivotStyle",
            }:
                _fail("Invalid Excel stylesheet collection structure.")

            if len(child):
                _fail("Unsupported Excel custom table styles.")

            counts[name] = _validate_count(child, 0)

        elif name == "colors":

            counts[name] = _validate_colors(child)

        else:

            _fail("Unsupported Excel stylesheet collection.")

    for name in REQUIRED_COLLECTIONS:

        if counts.get(name, 0) == 0:
            _fail("Required Excel stylesheet collection missing.")

    custom_formats = _validate_custom_formats(
        collections.get("numFmts")
    )

    for name in ("cellStyleXfs", "cellXfs"):

        _validate_style_references(
            collections.get(name),
            counts,
            custom_formats,
        )

    _validate_named_styles(
        collections.get("cellStyles"),
        counts,
    )

    return {
        "bytes": len(payload),
        "elements": stats["elements"],
        "collections": counts,
        "cell_style_count": counts["cellXfs"],
        "base_style_count": counts["cellStyleXfs"],
        "custom_number_format_count": len(custom_formats),
    }
