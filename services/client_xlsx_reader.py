"""Protected, bounded Excel reading for Client imports."""

import io
import warnings
import zipfile

from xml.etree import ElementTree

import openpyxl

from openpyxl import load_workbook
from openpyxl.utils.datetime import (
    CALENDAR_MAC_1904,
    CALENDAR_WINDOWS_1900,
    from_excel,
)

from .client_xlsx_graph import (
    ClientXlsxGraphError,
    validate_client_xlsx_graph,
)

from .client_xlsx_worksheet import (
    CLIENT_WORKSHEET_MAX_ROWS,
    CLIENT_WORKSHEET_MAX_COLUMNS,
    CLIENT_WORKSHEET_MAX_CELLS,
)


SUPPORTED_OPENPYXL_VERSION = "3.1.5"

PREFIX = (
    "{http://schemas.openxmlformats.org/"
    "spreadsheetml/2006/main}"
)

CELL = PREFIX + "c"
VALUE = PREFIX + "v"


class ClientXlsxReaderError(ValueError):
    """Safe rejection of a protected Client Excel workbook."""


def _fail(message):

    raise ClientXlsxReaderError(message)


def _verify_workbook_interpretation(workbook, validated):

    metadata = validated["workbook_metadata"]
    sheets = validated["graph"]["worksheets"]

    index = metadata["active_sheet_index"]

    if (
        type(index) is not int
        or not 0 <= index < len(sheets)
        or len(workbook.worksheets) != len(sheets)
        or len(sheets) != metadata["worksheet_count"]
    ):
        _fail("Excel reader worksheet inventory mismatch.")

    for observed, expected in zip(
        workbook.worksheets, sheets
    ):

        if observed.sheet_state != expected["state"]:
            _fail("Excel reader worksheet state mismatch.")

    if (
        workbook.active is not workbook.worksheets[index]
        or workbook.active.sheet_state != "visible"
    ):
        _fail("Excel reader active worksheet mismatch.")

    expected_epoch = (
        CALENDAR_MAC_1904
        if metadata["date1904"]
        else CALENDAR_WINDOWS_1900
    )

    if workbook.epoch != expected_epoch:
        _fail("Excel reader date system mismatch.")

    part = sheets[index]["target"]

    return validated["worksheet_inventory"][part]


def _validate_date_cell(cell, workbook):

    if cell.get("t", "n") != "n":
        return

    style_index = int(cell.get("s", "0"))

    if style_index not in workbook._date_formats:
        return

    node = cell.find(VALUE)

    if node is None or not node.text:
        return

    value = node.text

    # Match the pinned OpenPyXL numeric conversion behavior.
    try:

        if "." in value or "E" in value or "e" in value:
            number = float(value)
        else:
            number = int(value)

        from_excel(
            number,
            workbook.epoch,
            timedelta=(
                style_index in workbook._timedelta_formats
            ),
        )

    except (ValueError, OverflowError, TypeError):

        raise ClientXlsxReaderError(
            "Invalid Excel date or time serial value."
        ) from None


def _validate_date_serials(payload, workbook, validated):
    """Check numeric date conversions in every validated worksheet."""

    # This is a second pass over already validated immutable bytes.
    # Retain only one cell subtree, not an entire worksheet tree.

    with zipfile.ZipFile(
        io.BytesIO(payload), "r"
    ) as archive:

        for sheet in validated["graph"]["worksheets"]:

            with archive.open(
                sheet["target"], "r"
            ) as stream:

                stack = []
                current_cell = None

                for event, element in ElementTree.iterparse(
                    stream,
                    events=("start", "end"),
                ):

                    if event == "start":

                        stack.append(element)

                        if element.tag == CELL:
                            current_cell = element

                        continue

                    if element is current_cell:

                        _validate_date_cell(
                            element, workbook
                        )

                        current_cell = None

                    if current_cell is None:

                        element.clear()

                        if len(stack) > 1:
                            stack[-2].remove(element)

                    stack.pop()


def _read_validated_rows(worksheet, inventory):

    row_limit = inventory["materialization_rows"]
    column_limit = inventory["materialization_columns"]
    cell_limit = inventory["materialization_cells"]

    if (
        type(row_limit) is not int
        or type(column_limit) is not int
        or type(cell_limit) is not int
        or not 0 <= row_limit <= CLIENT_WORKSHEET_MAX_ROWS
        or not 0 <= column_limit <= CLIENT_WORKSHEET_MAX_COLUMNS
        or row_limit * column_limit != cell_limit
        or cell_limit > CLIENT_WORKSHEET_MAX_CELLS
    ):
        _fail("Invalid Excel reader resource inventory.")

    rows = []

    if row_limit and column_limit:

        iterator = worksheet.iter_rows(
            min_row=1,
            max_row=row_limit,
            min_col=1,
            max_col=column_limit,
            values_only=True,
        )

        try:

            for row in iterator:

                if len(rows) >= row_limit:
                    _fail("Excel reader row budget exceeded.")

                if len(row) != column_limit:
                    _fail("Excel reader row width mismatch.")

                if (
                    (len(rows) + 1) * column_limit
                    > cell_limit
                ):
                    _fail("Excel reader cell budget exceeded.")

                rows.append(list(row))

        finally:

            close = getattr(iterator, "close", None)

            if close is not None:
                close()

    if len(rows) < inventory["max_row"]:
        _fail("Excel reader worksheet row coverage mismatch.")

    return rows


def read_client_xlsx_rows(payload):
    """Return bounded active-sheet rows or a safe validation error.

    The graph must validate successfully before OpenPyXL is invoked.
    No partial rows are returned following a conversion failure.
    """

    if openpyxl.__version__ != SUPPORTED_OPENPYXL_VERSION:
        _fail("Unsupported Excel reader version.")

    try:

        validated = validate_client_xlsx_graph(payload)

    except ClientXlsxGraphError as exc:

        raise ClientXlsxReaderError(str(exc)) from None

    try:

        # Warning containment is supplemental. Numeric serial dates
        # are explicitly validated before worksheet materialization.
        # Runtime concurrency must be reviewed before app integration.
        with warnings.catch_warnings():

            warnings.simplefilter("error")

            with io.BytesIO(payload) as source:

                workbook = None

                try:

                    workbook = load_workbook(
                        source,
                        read_only=True,
                        data_only=True,
                        keep_links=False,
                        keep_vba=False,
                        rich_text=False,
                    )

                    inventory = (
                        _verify_workbook_interpretation(
                            workbook, validated
                        )
                    )

                    _validate_date_serials(
                        payload,
                        workbook,
                        validated,
                    )

                    rows = _read_validated_rows(
                        workbook.active,
                        inventory,
                    )

                finally:

                    if workbook is not None:
                        workbook.close()

        return rows

    except ClientXlsxReaderError:

        raise

    except Warning:

        raise ClientXlsxReaderError(
            "Excel workbook contains unsupported or invalid data."
        ) from None

    except Exception:

        raise ClientXlsxReaderError(
            "The Excel workbook could not be read."
        ) from None
