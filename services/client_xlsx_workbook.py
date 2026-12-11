"""Standalone Client XLSX workbook metadata protection."""

import io
import re

from xml.etree import ElementTree

from .client_xlsx_xml import (
    ClientXlsxXmlError,
    validate_client_xml_document,
)


CLIENT_WORKBOOK_MAX_BYTES = 256 * 1024
CLIENT_WORKBOOK_MAX_ELEMENTS = 4096
CLIENT_WORKBOOK_MAX_SHEETS = 64
CLIENT_WORKBOOK_MAX_VIEWS = 8
CLIENT_WORKBOOK_MAX_DEFINED_NAMES = 128
CLIENT_WORKBOOK_MAX_NAME_CHARS = 255
CLIENT_WORKBOOK_MAX_EXPRESSION_CHARS = 2048
CLIENT_WORKBOOK_MAX_ATTRIBUTE_CHARS = 512

SHEET_NS = (
    "http://schemas.openxmlformats.org/"
    "spreadsheetml/2006/main"
)

PREFIX = "{" + SHEET_NS + "}"

INDEX_PATTERN = re.compile(
    r"(?:0|[1-9][0-9]{0,9})"
)

BOOLEAN_VALUES = {"0", "1", "true", "false"}

VIEW_ATTRIBUTES = {
    "{http://schemas.microsoft.com/office/spreadsheetml/2015/revision2}uid",
    "visibility",
    "minimized",
    "showHorizontalScroll",
    "showVerticalScroll",
    "showSheetTabs",
    "xWindow",
    "yWindow",
    "windowWidth",
    "windowHeight",
    "tabRatio",
    "firstSheet",
    "activeTab",
    "autoFilterDateGrouping",
}

DEFINED_NAME_ATTRIBUTES = {
    "name",
    "comment",
    "customMenu",
    "description",
    "help",
    "statusBar",
    "localSheetId",
    "hidden",
    "function",
    "vbProcedure",
    "xlm",
    "functionGroupId",
    "shortcutKey",
    "publishToServer",
    "workbookParameter",
}


class ClientXlsxWorkbookError(ValueError):
    """Safe workbook metadata validation error."""



def is_supported_office_workbook_annotation(element):
    """Recognize bounded informational Office workbook metadata."""

    mc = "{http://schemas.openxmlformats.org/markup-compatibility/2006}"
    ac = "{http://schemas.microsoft.com/office/spreadsheetml/2010/11/ac}"
    xr = "{http://schemas.microsoft.com/office/spreadsheetml/2014/revision}"
    xr6 = "{http://schemas.microsoft.com/office/spreadsheetml/2016/revision6}"
    xr10 = "{http://schemas.microsoft.com/office/spreadsheetml/2016/revision10}"

    for item in element.iter():
        if (item.text or "").strip() or (item.tail or "").strip():
            return False

        if any(
            len(value) > CLIENT_WORKBOOK_MAX_ATTRIBUTE_CHARS
            for value in item.attrib.values()
        ):
            return False

    if element.tag == xr + "revisionPtr":
        allowed = {
            "revIDLastSave",
            "documentId",
            xr6 + "coauthVersionLast",
            xr6 + "coauthVersionMax",
            xr10 + "uidLastSave",
        }
        return not len(element) and set(element.attrib) <= allowed

    if element.tag == mc + "AlternateContent":
        if element.attrib or len(element) != 1:
            return False

        choice = element[0]

        if (
            choice.tag != mc + "Choice"
            or choice.attrib != {"Requires": "x15"}
            or len(choice) != 1
        ):
            return False

        annotation = choice[0]

        return (
            annotation.tag == ac + "absPath"
            and set(annotation.attrib) == {"url"}
            and not len(annotation)
        )

    return False


def _fail(message):
    raise ClientXlsxWorkbookError(message)


def _index(value, count, message):

    if (
        not isinstance(value, str)
        or INDEX_PATTERN.fullmatch(value) is None
    ):
        _fail(message)

    index = int(value)

    if index >= count:
        _fail(message)

    return index


def _validate_attributes(element):

    for value in element.attrib.values():

        if len(value) > CLIENT_WORKBOOK_MAX_ATTRIBUTE_CHARS:
            _fail("Excel workbook metadata attribute limit exceeded.")


def _validate_collection(element, message):

    if (
        element.attrib
        or (element.text or "").strip()
        or (element.tail or "").strip()
    ):
        _fail(message)


def _worksheet_states(root):

    sheets = root.find(PREFIX + "sheets")

    if sheets is None:
        _fail("Excel workbook worksheet declarations missing.")

    _validate_collection(
        sheets,
        "Invalid Excel workbook sheet declarations.",
    )

    if not len(sheets):
        _fail("Excel workbook worksheet declarations missing.")

    if len(sheets) > CLIENT_WORKBOOK_MAX_SHEETS:
        _fail("Excel workbook worksheet limit exceeded.")

    states = []

    for sheet in sheets:

        if (
            sheet.tag != PREFIX + "sheet"
            or len(sheet)
            or (sheet.text or "").strip()
            or (sheet.tail or "").strip()
        ):
            _fail("Invalid Excel workbook sheet declarations.")

        state = sheet.get("state", "visible")

        if state not in {
            "visible", "hidden", "veryHidden"
        }:
            _fail("Invalid Excel worksheet state.")

        states.append(state)

    return states


def _validate_views(root, states):

    views = root.find(PREFIX + "bookViews")

    selections = []
    view_count = 0

    if views is not None:

        _validate_collection(
            views,
            "Invalid Excel workbook view structure.",
        )

        view_count = len(views)

        if view_count > CLIENT_WORKBOOK_MAX_VIEWS:
            _fail("Excel workbook view limit exceeded.")

        for view in views:

            if (
                view.tag != PREFIX + "workbookView"
                or len(view)
                or (view.text or "").strip()
                or (view.tail or "").strip()
                or set(view.attrib) - VIEW_ATTRIBUTES
            ):
                _fail("Invalid Excel workbook view structure.")

            _validate_attributes(view)

            if view.get("visibility", "visible") not in {
                "visible", "hidden", "veryHidden"
            }:
                _fail("Invalid Excel workbook view visibility.")

            for attribute in (
                "minimized",
                "showHorizontalScroll",
                "showVerticalScroll",
                "showSheetTabs",
                "autoFilterDateGrouping",
            ):

                if (
                    attribute in view.attrib
                    and view.get(attribute) not in BOOLEAN_VALUES
                ):
                    _fail("Invalid Excel workbook view boolean.")

            active = _index(
                view.get("activeTab", "0"),
                len(states),
                "Invalid Excel active worksheet index.",
            )

            _index(
                view.get("firstSheet", "0"),
                len(states),
                "Invalid Excel first worksheet index.",
            )

            selections.append(active)

    if not selections:
        selections.append(0)

    if len(set(selections)) != 1:
        _fail("Conflicting Excel active worksheet declarations.")

    active = selections[0]

    if states[active] != "visible":
        _fail("Excel active worksheet is not visible.")

    return active, view_count


def _validate_date_system(root):

    properties = root.find(PREFIX + "workbookPr")

    if properties is None:
        return False

    if (
        len(properties)
        or (properties.text or "").strip()
        or (properties.tail or "").strip()
    ):
        _fail("Invalid Excel workbook properties structure.")

    _validate_attributes(properties)

    declaration = properties.get("date1904", "0")

    if declaration not in BOOLEAN_VALUES:
        _fail("Invalid Excel workbook date system.")

    return declaration in {"1", "true"}


def _validate_defined_names(root, sheet_count):

    definitions = root.find(PREFIX + "definedNames")

    if definitions is None:
        return 0, 0, 0

    _validate_collection(
        definitions,
        "Invalid Excel defined-name collection.",
    )

    if len(definitions) > CLIENT_WORKBOOK_MAX_DEFINED_NAMES:
        _fail("Excel defined-name count limit exceeded.")

    seen = set()
    global_count = 0
    local_count = 0

    for item in definitions:

        if (
            item.tag != PREFIX + "definedName"
            or len(item)
            or (item.tail or "").strip()
            or set(item.attrib) - DEFINED_NAME_ATTRIBUTES
        ):
            _fail("Invalid Excel defined-name structure.")

        _validate_attributes(item)

        name = item.get("name")

        if (
            not name
            or not name.strip()
            or len(name) > CLIENT_WORKBOOK_MAX_NAME_CHARS
            or any(
                ord(character) < 32 or ord(character) == 127
                for character in name
            )
        ):
            _fail("Invalid Excel defined-name identifier.")

        expression = item.text or ""

        if not expression.strip():
            _fail("Invalid Excel defined-name expression.")

        if len(expression) > CLIENT_WORKBOOK_MAX_EXPRESSION_CHARS:
            _fail("Excel defined-name expression limit exceeded.")

        scope = None

        if "localSheetId" in item.attrib:

            scope = _index(
                item.get("localSheetId"),
                sheet_count,
                "Invalid Excel defined-name worksheet scope.",
            )

            local_count += 1

        else:

            global_count += 1

        identifier = (scope, name.casefold())

        if identifier in seen:
            _fail("Duplicate Excel defined-name declaration.")

        seen.add(identifier)

        for attribute in (
            "hidden",
            "function",
            "vbProcedure",
            "xlm",
            "publishToServer",
            "workbookParameter",
        ):

            if (
                attribute in item.attrib
                and item.get(attribute) not in BOOLEAN_VALUES
            ):
                _fail("Invalid Excel defined-name boolean.")

        for attribute in (
            "function", "vbProcedure", "xlm", "publishToServer"
        ):

            if item.get(attribute) in {"1", "true"}:
                _fail("Unsupported Excel defined-name feature.")

    return len(definitions), global_count, local_count


def validate_client_xlsx_workbook_metadata(payload):
    """Validate worksheet selection and bounded workbook metadata.

    Worksheet identities and relationships must also be validated by
    the workbook graph guard. Defined-name expressions are bounded,
    not evaluated or treated as a complete formula grammar.
    """

    if not isinstance(payload, bytes) or not payload:
        _fail("Invalid Excel workbook metadata document.")

    if len(payload) > CLIENT_WORKBOOK_MAX_BYTES:
        _fail("Excel workbook metadata size limit exceeded.")

    try:

        stats = validate_client_xml_document(
            io.BytesIO(payload),
            remaining_elements=CLIENT_WORKBOOK_MAX_ELEMENTS,
        )

    except ClientXlsxXmlError as exc:

        if str(exc) == "Excel package XML element budget exceeded.":
            _fail("Excel workbook metadata element limit exceeded.")

        raise ClientXlsxWorkbookError(str(exc)) from None

    try:

        root = ElementTree.fromstring(payload)

    except (
        ElementTree.ParseError,
        ValueError,
        TypeError,
        LookupError,
    ):

        raise ClientXlsxWorkbookError(
            "Invalid Excel workbook metadata document."
        ) from None

    if root.tag != PREFIX + "workbook":
        _fail("Invalid Excel workbook document root.")

    if (root.text or "").strip():
        _fail("Invalid Excel workbook metadata structure.")

    seen = set()

    for child in root:

        if (
            (
                not child.tag.startswith(PREFIX)
                and not is_supported_office_workbook_annotation(child)
            )
            or child.tag in seen
            or (child.tail or "").strip()
        ):
            _fail("Invalid Excel workbook metadata structure.")

        seen.add(child.tag)

        if child.tag in {
            PREFIX + "externalReferences",
            PREFIX + "pivotCaches",
        }:
            _fail("Unsupported Excel workbook metadata.")

    states = _worksheet_states(root)

    active_index, view_count = _validate_views(
        root, states
    )

    date1904 = _validate_date_system(root)

    name_count, global_count, local_count = (
        _validate_defined_names(root, len(states))
    )

    return {
        "bytes": len(payload),
        "elements": stats["elements"],
        "worksheet_count": len(states),
        "active_sheet_index": active_index,
        "view_count": view_count,
        "date1904": date1904,
        "defined_name_count": name_count,
        "global_defined_name_count": global_count,
        "local_defined_name_count": local_count,
    }
