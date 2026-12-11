"""Streaming worksheet structure and coordinate validation."""

import io
import math
import re
import pyexpat

from datetime import date, datetime, time
from xml.etree import ElementTree

from .client_xlsx_xml import (
    ClientXlsxXmlError,
    validate_client_xml_document,
)


CLIENT_WORKSHEET_MAX_BYTES = 32 * 1024 * 1024
CLIENT_WORKSHEET_READ_CHUNK = 64 * 1024


# Raw worksheet limits include sparse and explicitly empty positions.
# The normalized Client data row limit is enforced separately.
CLIENT_WORKSHEET_MAX_ROWS = 100_000
CLIENT_WORKSHEET_MAX_COLUMNS = 200
CLIENT_WORKSHEET_MAX_CELLS = 1_000_000

EXCEL_MAX_ROWS = 1_048_576
EXCEL_MAX_COLUMNS = 16_384

SHEET_NS = (
    "http://schemas.openxmlformats.org/"
    "spreadsheetml/2006/main"
)

PREFIX = SHEET_NS + " "

WORKSHEET = PREFIX + "worksheet"
DIMENSION = PREFIX + "dimension"
SHEET_DATA = PREFIX + "sheetData"
ROW = PREFIX + "row"
CELL = PREFIX + "c"
VALUE = PREFIX + "v"
FORMULA = PREFIX + "f"
INLINE_STRING = PREFIX + "is"

ROW_PATTERN = re.compile(r"[1-9][0-9]{0,6}")

COORDINATE_PATTERN = re.compile(
    r"([A-Z]{1,3})([1-9][0-9]{0,6})"
)



CLIENT_WORKSHEET_MAX_SHARED_STRINGS = 100_000
CLIENT_WORKSHEET_MAX_SHARED_STRING_CHARS = 32_767
CLIENT_WORKSHEET_MAX_SHARED_TABLE_CHARS = 8 * 1024 * 1024
CLIENT_WORKSHEET_MAX_CELL_STYLES = 1024
CLIENT_WORKSHEET_MAX_REFERENCE_CHARS = 10

REFERENCE_PATTERN = re.compile(
    r"(?:0|[1-9][0-9]{0,9})"
)


CLIENT_CELL_MAX_TEXT_CHARS = 32_767
CLIENT_CELL_MAX_FORMULA_CHARS = 8192
CLIENT_CELL_MAX_NUMERIC_CHARS = 128
CLIENT_CELL_MAX_ELEMENTS = 512
CLIENT_CELL_MAX_TOTAL_CHARS = 65_536
CLIENT_CELL_MAX_ATTRIBUTE_CHARS = 512
CLIENT_CELL_MAX_TOTAL_ATTRIBUTE_CHARS = 8192
CLIENT_CELL_MAX_RICH_TEXT_RUNS = 128

CELL_TYPES = {
    "n", "s", "str", "inlineStr", "b", "d", "e",
}

NUMERIC_PATTERN = re.compile(
    r"[+-]?(?:[0-9]+(?:[.][0-9]*)?|[.][0-9]+)"
    r"(?:[eE][+-]?[0-9]+)?"
)

ISO_DATE_PATTERN = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}"
)

ISO_TIME_PATTERN = (
    r"[0-9]{2}:[0-9]{2}"
    r"(?::[0-9]{2}(?:[.][0-9]{1,3})?)?"
)

ISO_DATETIME_PATTERN = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T"
    + ISO_TIME_PATTERN + r"Z?"
)

ISO_CLOCK_PATTERN = re.compile(
    ISO_TIME_PATTERN + r"Z?"
)

CELL_ERROR_VALUES = {
    "#NULL!", "#DIV/0!", "#VALUE!", "#REF!",
    "#NAME?", "#NUM!", "#N/A", "#GETTING_DATA",
    "#SPILL!", "#CALC!", "#FIELD!", "#BLOCKED!",
    "#UNKNOWN!", "#CONNECT!", "#BUSY!",
}

FORMULA_TYPES = {
    "normal", "shared", "array", "dataTable",
}

RICH_FORMATTING_TAGS = {
    "rFont", "charset", "family", "b", "i",
    "strike", "outline", "shadow", "condense",
    "extend", "color", "sz", "u",
    "vertAlign", "scheme",
}


# Expanded characters account for repeated shared-string references.
# These are work budgets, not exact Python memory measurements.
CLIENT_WORKSHEET_MAX_EXPANDED_CHARS = 8 * 1024 * 1024
CLIENT_WORKSHEET_MAX_FORMULA_CHARS = 1024 * 1024

CLIENT_WORKBOOK_MAX_WORKSHEETS = 64
CLIENT_WORKBOOK_MAX_MATERIALIZATION_ROWS = 100_000
CLIENT_WORKBOOK_MAX_MATERIALIZATION_CELLS = 1_000_000
CLIENT_WORKBOOK_MAX_EXPANDED_CHARS = 16 * 1024 * 1024
CLIENT_WORKBOOK_MAX_FORMULA_CHARS = 2 * 1024 * 1024

class ClientXlsxWorksheetError(ValueError):
    """Safe worksheet validation error."""


def _fail(message):
    raise ClientXlsxWorksheetError(message)


def _row_number(value):

    if (
        not isinstance(value, str)
        or ROW_PATTERN.fullmatch(value) is None
    ):
        _fail("Invalid Excel worksheet row index.")

    number = int(value)

    if number > EXCEL_MAX_ROWS:
        _fail("Excel worksheet row index outside supported range.")

    return number


def _coordinate(value):

    if not isinstance(value, str):
        _fail("Invalid Excel worksheet cell coordinate.")

    match = COORDINATE_PATTERN.fullmatch(value)

    if match is None:
        _fail("Invalid Excel worksheet cell coordinate.")

    letters, row_text = match.groups()

    column = 0

    for character in letters:

        column = (
            column * 26
            + ord(character)
            - ord("A")
            + 1
        )

    row = int(row_text)

    if row > EXCEL_MAX_ROWS or column > EXCEL_MAX_COLUMNS:
        _fail("Excel worksheet cell coordinate outside supported range.")

    return column, row


def _dimension_bounds(value):

    if not isinstance(value, str):
        _fail("Invalid Excel worksheet dimension.")

    parts = value.split(":")

    if len(parts) not in (1, 2):
        _fail("Invalid Excel worksheet dimension.")

    try:

        min_column, min_row = _coordinate(parts[0])

        max_column, max_row = _coordinate(parts[-1])

    except ClientXlsxWorksheetError:

        raise ClientXlsxWorksheetError(
            "Invalid Excel worksheet dimension."
        ) from None

    if min_column > max_column or min_row > max_row:
        _fail("Invalid Excel worksheet dimension.")

    return min_column, min_row, max_column, max_row



def _validate_reference_context(
    shared_string_lengths,
    cell_style_count,
):
    """Require bounded resource inventories, not uploaded text."""

    if (
        type(shared_string_lengths) is not tuple
        or len(shared_string_lengths)
        > CLIENT_WORKSHEET_MAX_SHARED_STRINGS
    ):
        _fail("Invalid Excel shared-string resource inventory.")

    total = 0

    for length in shared_string_lengths:

        if (
            type(length) is not int
            or not 0 <= length
            <= CLIENT_WORKSHEET_MAX_SHARED_STRING_CHARS
        ):
            _fail("Invalid Excel shared-string resource inventory.")

        total += length

        if total > CLIENT_WORKSHEET_MAX_SHARED_TABLE_CHARS:
            _fail("Invalid Excel shared-string resource inventory.")

    if (
        type(cell_style_count) is not int
        or not 1 <= cell_style_count
        <= CLIENT_WORKSHEET_MAX_CELL_STYLES
    ):
        _fail("Invalid Excel cell style resource inventory.")


def _reference_index(value, count, message):

    if (
        not isinstance(value, str)
        or len(value) > CLIENT_WORKSHEET_MAX_REFERENCE_CHARS
        or REFERENCE_PATTERN.fullmatch(value) is None
    ):
        _fail(message)

    index = int(value)

    if index >= count:
        _fail(message)

    return index



def _et_name(name):

    if " " not in name:
        return name

    namespace, local = name.rsplit(" ", 1)

    return "{" + namespace + "}" + local


def _sheet_tag(name):

    return "{" + SHEET_NS + "}" + name


def _validate_numeric_value(value):

    if (
        len(value) > CLIENT_CELL_MAX_NUMERIC_CHARS
        or NUMERIC_PATTERN.fullmatch(value) is None
    ):
        _fail("Invalid Excel numeric cell value.")

    try:

        number = float(value)

    except (ValueError, OverflowError):

        raise ClientXlsxWorksheetError(
            "Invalid Excel numeric cell value."
        ) from None

    if not math.isfinite(number):
        _fail("Invalid Excel numeric cell value.")


def _validate_iso_value(value):

    try:

        if ISO_DATE_PATTERN.fullmatch(value):

            date.fromisoformat(value)

        elif ISO_DATETIME_PATTERN.fullmatch(value):

            datetime.fromisoformat(value.removesuffix("Z"))

        elif ISO_CLOCK_PATTERN.fullmatch(value):

            time.fromisoformat(value.removesuffix("Z"))

        else:

            _fail("Invalid Excel ISO date or time value.")

    except (ValueError, OverflowError):

        raise ClientXlsxWorksheetError(
            "Invalid Excel ISO date or time value."
        ) from None


def _inline_text_length(element):

    space_attribute = (
        "{http://www.w3.org/XML/1998/namespace}space"
    )

    def plain_text_length(node):

        if (
            node.tag != _sheet_tag("t")
            or len(node)
            or (node.tail or "").strip()
            or set(node.attrib) - {space_attribute}
            or node.get(space_attribute, "default")
            not in {"default", "preserve"}
        ):
            _fail("Invalid Excel inline-string structure.")

        return len(node.text or "")

    def validate_formatting(node):

        if (
            node.attrib
            or (node.text or "").strip()
            or (node.tail or "").strip()
        ):
            _fail("Invalid Excel inline-string formatting.")

        seen = set()

        allowed = {
            _sheet_tag(name)
            for name in RICH_FORMATTING_TAGS
        }

        for child in node:

            if (
                child.tag not in allowed
                or child.tag in seen
                or len(child)
                or (child.text or "").strip()
                or (child.tail or "").strip()
            ):
                _fail("Invalid Excel inline-string formatting.")

            seen.add(child.tag)

    if (
        element.attrib
        or (element.text or "").strip()
        or (element.tail or "").strip()
    ):
        _fail("Invalid Excel inline-string structure.")

    if not len(element):
        return 0

    if (
        len(element) == 1
        and element[0].tag == _sheet_tag("t")
    ):

        length = plain_text_length(element[0])

    else:

        if len(element) > CLIENT_CELL_MAX_RICH_TEXT_RUNS:
            _fail("Excel inline-string run limit exceeded.")

        length = 0

        for run in element:

            if (
                run.tag != _sheet_tag("r")
                or run.attrib
                or (run.text or "").strip()
                or (run.tail or "").strip()
            ):
                _fail("Invalid Excel inline-string structure.")

            if len(run) == 1:

                text_node = run[0]

            elif (
                len(run) == 2
                and run[0].tag == _sheet_tag("rPr")
            ):

                validate_formatting(run[0])

                text_node = run[1]

            else:

                _fail("Invalid Excel inline-string structure.")

            length += plain_text_length(text_node)

            if length > CLIENT_CELL_MAX_TEXT_CHARS:
                _fail("Excel cell text limit exceeded.")

    if length > CLIENT_CELL_MAX_TEXT_CHARS:
        _fail("Excel cell text limit exceeded.")

    return length


class _BoundedCellValue:
    """Temporarily retain only one bounded cell subtree."""

    def __init__(self):

        self.builder = ElementTree.TreeBuilder()
        self.elements = 0
        self.characters = 0
        self.attribute_characters = 0

    def start(self, tag, attributes):

        self.elements += 1

        if self.elements > CLIENT_CELL_MAX_ELEMENTS:
            _fail("Excel cell element limit exceeded.")

        for value in attributes.values():

            if len(value) > CLIENT_CELL_MAX_ATTRIBUTE_CHARS:
                _fail("Excel cell attribute limit exceeded.")

            self.attribute_characters += len(value)

            if (
                self.attribute_characters
                > CLIENT_CELL_MAX_TOTAL_ATTRIBUTE_CHARS
            ):
                _fail("Excel cell attribute limit exceeded.")

        self.builder.start(
            _et_name(tag),
            {
                _et_name(name): value
                for name, value in attributes.items()
            },
        )

    def data(self, text):

        self.characters += len(text)

        if self.characters > CLIENT_CELL_MAX_TOTAL_CHARS:
            _fail("Excel cell character budget exceeded.")

        self.builder.data(text)

    def end(self, tag):

        self.builder.end(_et_name(tag))

    def finish(self):

        root = self.builder.close()

        cell_type = root.get("t", "n")

        if cell_type not in CELL_TYPES:
            _fail("Unsupported Excel worksheet cell type.")

        value_node = root.find(_sheet_tag("v"))
        formula = root.find(_sheet_tag("f"))
        inline = root.find(_sheet_tag("is"))

        formula_count = 0
        formula_characters = 0
        inline_characters = 0
        scalar_characters = 0

        if any(
            (child.tail or "").strip()
            for child in root
        ):
            _fail("Invalid Excel worksheet cell content structure.")

        if formula is not None:

            formula_count = 1
            formula_characters = len(formula.text or "")

            if formula_characters > CLIENT_CELL_MAX_FORMULA_CHARS:
                _fail("Excel cell formula length limit exceeded.")

            if formula.get("t", "normal") not in FORMULA_TYPES:
                _fail("Unsupported Excel cell formula type.")

            if (
                value_node is not None
                and list(root).index(formula)
                > list(root).index(value_node)
            ):
                _fail("Invalid Excel cell formula placement.")

        if cell_type == "inlineStr":

            if value_node is not None or formula is not None:
                _fail("Conflicting Excel worksheet cell content.")

            if inline is not None:
                inline_characters = _inline_text_length(inline)

        else:

            if inline is not None:
                _fail("Conflicting Excel worksheet cell content.")

            if value_node is not None and value_node.attrib:
                _fail("Invalid Excel worksheet value structure.")

            value = (
                value_node.text or ""
                if value_node is not None else ""
            )

            if cell_type != "s":

                scalar_characters = len(value)

                if scalar_characters > CLIENT_CELL_MAX_TEXT_CHARS:
                    _fail("Excel cell text limit exceeded.")

                if value:

                    if cell_type == "n":

                        _validate_numeric_value(value)

                    elif cell_type == "b":

                        if value not in {"0", "1"}:
                            _fail("Invalid Excel Boolean cell value.")

                    elif cell_type == "d":

                        _validate_iso_value(value)

                    elif cell_type == "e":

                        if value not in CELL_ERROR_VALUES:
                            _fail("Invalid Excel error cell value.")

        return (
            inline_characters,
            scalar_characters,
            formula_count,
            formula_characters,
        )


def _scan_worksheet(
    payload,
    shared_string_lengths,
    cell_style_count,
):

    stack = []

    dimension_seen = False
    data_seen = False
    declared_bounds = None

    row_count = 0
    cell_count = 0

    implicit_rows = 0
    implicit_cells = 0

    current_row = 0
    current_column = 0

    first_row = None

    min_cell_row = None
    min_cell_column = None

    max_cell_row = 0
    max_cell_column = 0

    cell_children = set()

    current_cell_type = None
    current_shared_value = ""

    shared_string_references = 0
    shared_string_characters = 0
    max_shared_string_index = None

    cell_validator = None
    inline_string_characters = 0
    scalar_text_characters = 0
    formula_count = 0
    formula_characters = 0

    style_reference_count = 0
    max_style_index = None


    structural_tags = {
        WORKSHEET, DIMENSION, SHEET_DATA, ROW, CELL,
    }

    cell_content_tags = {
        VALUE, FORMULA, INLINE_STRING,
    }

    def start_element(tag, attributes):

        nonlocal dimension_seen, data_seen, declared_bounds
        nonlocal row_count, cell_count
        nonlocal implicit_rows, implicit_cells
        nonlocal current_row, current_column, first_row
        nonlocal min_cell_row, min_cell_column
        nonlocal max_cell_row, max_cell_column
        nonlocal cell_children

        nonlocal current_cell_type, current_shared_value
        nonlocal style_reference_count, max_style_index
        nonlocal cell_validator


        parent = stack[-1] if stack else None

        if parent is None:

            if tag != WORKSHEET:
                _fail("Invalid Excel worksheet document root.")

            stack.append(tag)
            return

        if parent in {DIMENSION, VALUE, FORMULA}:
            _fail("Invalid Excel worksheet element structure.")

        if parent == SHEET_DATA and tag != ROW:
            _fail("Invalid Excel worksheet row structure.")

        if parent == ROW and tag != CELL:
            _fail("Invalid Excel worksheet cell structure.")

        if parent == CELL:

            if (
                tag not in cell_content_tags
                or tag in cell_children
            ):
                _fail("Invalid Excel worksheet cell content structure.")

            cell_children.add(tag)

        if tag in cell_content_tags and parent != CELL:
            _fail("Misplaced Excel worksheet cell content.")

        if tag == WORKSHEET:
            _fail("Misplaced Excel worksheet structural element.")

        if tag == DIMENSION:

            if parent != WORKSHEET:
                _fail("Misplaced Excel worksheet structural element.")

            if dimension_seen or data_seen:
                _fail("Invalid Excel worksheet dimension placement.")

            if set(attributes) != {"ref"}:
                _fail("Invalid Excel worksheet dimension.")

            declared_bounds = _dimension_bounds(
                attributes["ref"]
            )

            dimension_seen = True

        elif tag == SHEET_DATA:

            if parent != WORKSHEET:
                _fail("Misplaced Excel worksheet structural element.")

            if data_seen:
                _fail("Duplicate Excel worksheet data collection.")

            if attributes:
                _fail("Invalid Excel worksheet data structure.")

            data_seen = True

        elif tag == ROW:

            if parent != SHEET_DATA:
                _fail("Misplaced Excel worksheet structural element.")

            if "r" in attributes:

                number = _row_number(attributes["r"])

            else:

                number = current_row + 1
                implicit_rows += 1

                if number > EXCEL_MAX_ROWS:
                    _fail(
                        "Excel worksheet row index outside supported range."
                    )

            if number <= current_row:
                _fail("Excel worksheet rows are not strictly increasing.")

            current_row = number
            current_column = 0

            if first_row is None:
                first_row = number

            row_count += 1

        elif tag == CELL:

            if parent != ROW:
                _fail("Misplaced Excel worksheet structural element.")

            if "r" in attributes:

                column, row = _coordinate(attributes["r"])

                if row != current_row:
                    _fail(
                        "Excel worksheet cell coordinate disagrees with row."
                    )

            else:

                column = current_column + 1
                row = current_row
                implicit_cells += 1

                if column > EXCEL_MAX_COLUMNS:
                    _fail(
                        "Excel worksheet cell coordinate outside supported range."
                    )

            if column <= current_column:
                _fail(
                    "Excel worksheet cells are not strictly increasing."
                )

            current_column = column
            cell_count += 1
            cell_children = set()

            current_cell_type = attributes.get("t", "n")
            current_shared_value = ""

            style_index = _reference_index(
                attributes.get("s", "0"),
                cell_style_count,
                "Invalid Excel worksheet cell style reference.",
            )

            if "s" in attributes:
                style_reference_count += 1

            if max_style_index is None:
                max_style_index = style_index
            else:
                max_style_index = max(
                    max_style_index, style_index
                )


            if min_cell_row is None:
                min_cell_row = row
                min_cell_column = column
            else:
                min_cell_row = min(min_cell_row, row)
                min_cell_column = min(min_cell_column, column)

            max_cell_row = max(max_cell_row, row)

            max_cell_column = max(
                max_cell_column, column
            )

        if tag == CELL:
            cell_validator = _BoundedCellValue()

        if cell_validator is not None:
            cell_validator.start(tag, attributes)

        stack.append(tag)

    def end_element(tag):

        nonlocal cell_validator
        nonlocal inline_string_characters
        nonlocal scalar_text_characters
        nonlocal formula_count, formula_characters

        if not stack or stack[-1] != tag:
            _fail("Invalid Excel worksheet structure.")


        nonlocal shared_string_references
        nonlocal shared_string_characters
        nonlocal max_shared_string_index

        if tag == CELL and current_cell_type == "s":

            index = _reference_index(
                current_shared_value,
                len(shared_string_lengths),
                "Invalid Excel worksheet shared-string reference.",
            )

            shared_string_references += 1

            shared_string_characters += (
                shared_string_lengths[index]
            )

            if max_shared_string_index is None:
                max_shared_string_index = index
            else:
                max_shared_string_index = max(
                    max_shared_string_index, index
                )


        if cell_validator is not None:

            cell_validator.end(tag)

            if tag == CELL:

                inline, scalar, formulas, formula_chars = (
                    cell_validator.finish()
                )

                inline_string_characters += inline
                scalar_text_characters += scalar
                formula_count += formulas
                formula_characters += formula_chars

                if (
                    shared_string_characters
                    + inline_string_characters
                    + scalar_text_characters
                    > CLIENT_WORKSHEET_MAX_EXPANDED_CHARS
                ):
                    _fail(
                        "Excel worksheet expanded text budget exceeded."
                    )

                if (
                    formula_characters
                    > CLIENT_WORKSHEET_MAX_FORMULA_CHARS
                ):
                    _fail(
                        "Excel worksheet formula character budget exceeded."
                    )

                cell_validator = None

        stack.pop()

    def character_data(text):
        nonlocal current_shared_value

        if cell_validator is not None:
            cell_validator.data(text)

        if (
            stack
            and stack[-1] == VALUE
            and current_cell_type == "s"
        ):

            if (
                len(current_shared_value) + len(text)
                > CLIENT_WORKSHEET_MAX_REFERENCE_CHARS
            ):
                _fail("Invalid Excel worksheet shared-string reference.")

            current_shared_value += text



        if (
            stack
            and stack[-1] in structural_tags
            and text.strip()
        ):
            _fail("Invalid Excel worksheet text structure.")

    parser = pyexpat.ParserCreate(
        namespace_separator=" "
    )

    if not (
        hasattr(parser, "SetReparseDeferralEnabled")
        and hasattr(parser, "GetReparseDeferralEnabled")
    ):
        _fail("Required Excel XML parser protection unavailable.")

    parser.SetReparseDeferralEnabled(True)

    if not parser.GetReparseDeferralEnabled():
        _fail("Required Excel XML parser protection unavailable.")

    parser.SetParamEntityParsing(
        pyexpat.XML_PARAM_ENTITY_PARSING_NEVER
    )

    def reject_doctype(*args):
        _fail("Excel XML document type prohibited.")

    def reject_instruction(*args):
        _fail("Excel XML processing instruction prohibited.")

    parser.StartDoctypeDeclHandler = reject_doctype
    parser.EntityDeclHandler = reject_doctype
    parser.ExternalEntityRefHandler = reject_doctype
    parser.ProcessingInstructionHandler = reject_instruction

    parser.StartElementHandler = start_element
    parser.EndElementHandler = end_element
    parser.CharacterDataHandler = character_data

    try:

        for offset in range(
            0, len(payload), CLIENT_WORKSHEET_READ_CHUNK
        ):

            parser.Parse(
                payload[
                    offset:offset + CLIENT_WORKSHEET_READ_CHUNK
                ],
                False,
            )

        parser.Parse(b"", True)

    except pyexpat.ExpatError:

        raise ClientXlsxWorksheetError(
            "Invalid Excel worksheet XML document."
        ) from None

    if stack:
        _fail("Invalid Excel worksheet structure.")

    if not data_seen:
        _fail("Excel worksheet data collection missing.")

    actual_cell_bounds = None

    if cell_count:

        actual_cell_bounds = (
            min_cell_column,
            min_cell_row,
            max_cell_column,
            max_cell_row,
        )

    return {
        "declared_bounds": declared_bounds,
        "actual_cell_bounds": actual_cell_bounds,
        "first_row": first_row,
        "max_row": current_row,
        "max_column": max_cell_column,
        "row_count": row_count,
        "cell_count": cell_count,
        "implicit_row_count": implicit_rows,
        "implicit_cell_count": implicit_cells,
        "shared_string_references": shared_string_references,
        "shared_string_characters": shared_string_characters,
        "max_shared_string_index": max_shared_string_index,
        "style_reference_count": style_reference_count,
        "max_style_index": max_style_index,
        "inline_string_characters": inline_string_characters,
        "scalar_text_characters": scalar_text_characters,
        "formula_count": formula_count,
        "formula_characters": formula_characters,
        "expanded_text_characters": (
            shared_string_characters
            + inline_string_characters
            + scalar_text_characters
        ),
    }



def _validate_materialization(inventory):
    """Bound potential worksheet materialization before loading cells.

    Account for declared dimensions, actual coordinates, sparse rows
    and empty positions beginning at A1. The returned rectangle is a
    conservative upper bound, not an assertion of populated cells.
    """

    declared = inventory["declared_bounds"]
    actual = inventory["actual_cell_bounds"]

    rows = inventory["max_row"]
    columns = inventory["max_column"]

    if declared is not None:

        min_column, min_row, max_column, max_row = declared

        rows = max(rows, max_row)
        columns = max(columns, max_column)

        if actual is not None:

            (
                actual_min_column,
                actual_min_row,
                actual_max_column,
                actual_max_row,
            ) = actual

            if (
                actual_min_column < min_column
                or actual_min_row < min_row
                or actual_max_column > max_column
                or actual_max_row > max_row
            ):
                _fail(
                    "Excel worksheet dimensions do not cover actual cells."
                )

    if rows > CLIENT_WORKSHEET_MAX_ROWS:
        _fail("Excel worksheet row limit exceeded.")

    if columns > CLIENT_WORKSHEET_MAX_COLUMNS:
        _fail("Excel worksheet column limit exceeded.")

    # Explicit blank rows still represent row materialization work.
    # Use a minimum accounting width of one when rows exist.
    if rows:
        columns = max(columns, 1)

    materialized_cells = rows * columns

    if materialized_cells > CLIENT_WORKSHEET_MAX_CELLS:
        _fail("Excel worksheet materialization limit exceeded.")

    return {
        "materialization_rows": rows,
        "materialization_columns": columns,
        "materialization_cells": materialized_cells,
    }



class ClientXlsxWorksheetBudget:
    """Accumulate validated worksheet inventories without cell values."""

    FIELDS = (
        "materialization_rows",
        "materialization_cells",
        "cell_count",
        "shared_string_references",
        "expanded_text_characters",
        "formula_count",
        "formula_characters",
    )

    def __init__(self):

        self._totals = {
            field: 0 for field in self.FIELDS
        }

        self._worksheet_count = 0

    def add(self, inventory):
        """Accept one verified inventory atomically."""

        if not isinstance(inventory, dict):
            _fail("Invalid Excel worksheet budget inventory.")

        values = {}

        for field in self.FIELDS:

            value = inventory.get(field)

            if type(value) is not int or value < 0:
                _fail("Invalid Excel worksheet budget inventory.")

            values[field] = value

        if (
            values["cell_count"]
            > values["materialization_cells"]
            or values["shared_string_references"]
            > values["cell_count"]
            or values["formula_count"]
            > values["cell_count"]
        ):
            _fail("Invalid Excel worksheet budget inventory.")

        next_count = self._worksheet_count + 1

        if next_count > CLIENT_WORKBOOK_MAX_WORKSHEETS:
            _fail("Excel workbook worksheet budget exceeded.")

        proposed = {
            field: self._totals[field] + values[field]
            for field in self.FIELDS
        }

        limits = (
            (
                "materialization_rows",
                CLIENT_WORKBOOK_MAX_MATERIALIZATION_ROWS,
                "Excel workbook row budget exceeded.",
            ),
            (
                "materialization_cells",
                CLIENT_WORKBOOK_MAX_MATERIALIZATION_CELLS,
                "Excel workbook materialization budget exceeded.",
            ),
            (
                "expanded_text_characters",
                CLIENT_WORKBOOK_MAX_EXPANDED_CHARS,
                "Excel workbook expanded text budget exceeded.",
            ),
            (
                "formula_characters",
                CLIENT_WORKBOOK_MAX_FORMULA_CHARS,
                "Excel workbook formula character budget exceeded.",
            ),
        )

        for field, limit, message in limits:

            if proposed[field] > limit:
                _fail(message)

        self._totals = proposed
        self._worksheet_count = next_count

    def snapshot(self):
        """Return independent resource statistics."""

        return {
            "worksheet_count": self._worksheet_count,
            **self._totals,
        }


def validate_client_xlsx_worksheet(
    payload,
    *,
    shared_string_lengths=(),
    cell_style_count=1,
):
    """Validate worksheet structure without materializing cells.

    The returned inventory contains only resource statistics and
    coordinates, never uploaded cell values.

    Worksheet dimensions and potential materialization are bounded.
    Cell resource references are validated against bounded inventories.
    Individual cell values and inline text are bounded.
    Worksheet character budgets are enforced during scanning.
    Workbook-wide totals require ClientXlsxWorksheetBudget.
    """

    if not isinstance(payload, bytes) or not payload:
        _fail("Invalid Excel worksheet document.")

    if len(payload) > CLIENT_WORKSHEET_MAX_BYTES:
        _fail("Excel worksheet document size limit exceeded.")

    try:

        stats = validate_client_xml_document(
            io.BytesIO(payload)
        )

    except ClientXlsxXmlError as exc:

        raise ClientXlsxWorksheetError(
            str(exc)
        ) from None

    _validate_reference_context(
        shared_string_lengths,
        cell_style_count,
    )

    inventory = _scan_worksheet(
        payload,
        shared_string_lengths,
        cell_style_count,
    )
    inventory.update(_validate_materialization(inventory))

    inventory["bytes"] = len(payload)
    inventory["elements"] = stats["elements"]

    return inventory
