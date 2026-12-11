"""Standalone workbook-wide relationship consistency protection."""

import io
import re
import zipfile

from xml.etree import ElementTree

from .client_xlsx_manifest import RELATIONSHIP_TYPE

from .client_xlsx_package import (
    ClientXlsxPackageError,
    validate_client_xlsx_package,
)

from .client_xlsx_relationships import (
    CLIENT_RELATIONSHIP_MAX_BYTES,
    ROOT_RELATIONSHIPS,
    WORKSHEET_REL,
    WORKSHEET_TYPE,
    STYLES_TYPE,
    THEME_TYPE,
    CORE_PROPERTIES_TYPE,
    EXTENDED_PROPERTIES_TYPE,
    CUSTOM_PROPERTIES_TYPE,
    ClientXlsxRelationshipError,
    relationship_part_name,
    validate_client_xlsx_relationship_document,
)

from .client_xlsx_xml import (
    ClientXlsxXmlError,
    validate_client_xml_document,
)


from .client_xlsx_shared_strings import (
    CLIENT_SHARED_MAX_BYTES,
    ClientXlsxSharedStringError,
    validate_client_xlsx_shared_strings,
)


from .client_xlsx_styles import (
    CLIENT_STYLE_MAX_BYTES,
    ClientXlsxStyleError,
    validate_client_xlsx_styles,
)


from .client_xlsx_metadata import (
    PART_LIMITS as CLIENT_METADATA_PART_LIMITS,
    ClientXlsxMetadataError,
    validate_client_xlsx_metadata,
)


from .client_xlsx_workbook import (
    ClientXlsxWorkbookError,
    validate_client_xlsx_workbook_metadata,
    is_supported_office_workbook_annotation,
)

from .client_xlsx_worksheet import (
    CLIENT_WORKSHEET_MAX_BYTES,
    ClientXlsxWorksheetBudget,
    ClientXlsxWorksheetError,
    validate_client_xlsx_worksheet,
)


CLIENT_WORKBOOK_MAX_BYTES = 256 * 1024
CLIENT_WORKBOOK_MAX_ELEMENTS = 4096
CLIENT_WORKBOOK_MAX_SHEETS = 64
CLIENT_GRAPH_MAX_RELATIONSHIPS = 1024

SHEET_NS = (
    "http://schemas.openxmlformats.org/"
    "spreadsheetml/2006/main"
)

DOCUMENT_REL_NS = (
    "http://schemas.openxmlformats.org/"
    "officeDocument/2006/relationships"
)

SHEET_ID_ATTRIBUTE = (
    "{" + DOCUMENT_REL_NS + "}id"
)

FIXED_PART_TYPES = {
    "xl/styles.xml": STYLES_TYPE,
    "xl/theme/theme1.xml": THEME_TYPE,
    "docProps/core.xml": CORE_PROPERTIES_TYPE,
    "docProps/app.xml": EXTENDED_PROPERTIES_TYPE,
    "docProps/custom.xml": CUSTOM_PROPERTIES_TYPE,
}


class ClientXlsxGraphError(ValueError):
    """Safe workbook consistency validation error."""


def _fail(message):
    raise ClientXlsxGraphError(message)


def _read_bounded_part(archive, name, limit, limit_message):

    info = archive.getinfo(name)

    if info.file_size > limit:
        _fail(limit_message)

    with archive.open(info, "r") as stream:
        payload = stream.read(limit + 1)

    if len(payload) > limit:
        _fail(limit_message)

    if len(payload) != info.file_size:
        _fail("Inconsistent Excel workbook data.")

    return payload


def _validate_fixed_parts(effective_types):

    fixed_by_type = {
        content_type: name
        for name, content_type in FIXED_PART_TYPES.items()
    }

    fixed_by_identity = {
        name.casefold(): name
        for name in FIXED_PART_TYPES
    }

    for name, content_type in effective_types.items():

        canonical = fixed_by_identity.get(name.casefold())

        if canonical is not None and (
            name != canonical
            or content_type != FIXED_PART_TYPES[canonical]
        ):
            _fail("Invalid Excel fixed-path component.")

        expected_name = fixed_by_type.get(content_type)

        if expected_name is not None and name != expected_name:
            _fail("Invalid Excel fixed-path component.")


def _validate_workbook_sheets(payload, workbook_relationships):

    try:

        validate_client_xml_document(
            io.BytesIO(payload),
            remaining_elements=CLIENT_WORKBOOK_MAX_ELEMENTS,
        )

    except ClientXlsxXmlError as exc:

        if str(exc) == (
            "Excel package XML element budget exceeded."
        ):
            _fail("Excel workbook metadata element limit exceeded.")

        raise ClientXlsxGraphError(str(exc)) from None

    root = ElementTree.fromstring(payload)

    prefix = "{" + SHEET_NS + "}"

    if root.tag != prefix + "workbook":
        _fail("Invalid Excel workbook document root.")

    child_tags = set()

    for child in root:

        if (
            (
                not child.tag.startswith(prefix)
                and not is_supported_office_workbook_annotation(child)
            )
            or child.tag in child_tags
        ):
            _fail("Invalid Excel workbook metadata structure.")

        child_tags.add(child.tag)

        if child.tag in {
            prefix + "externalReferences",
            prefix + "pivotCaches",
        }:
            _fail("Unsupported Excel workbook metadata.")

    sheets_element = root.find(prefix + "sheets")

    if (
        sheets_element is None
        or sheets_element.attrib
        or (sheets_element.text or "").strip()
    ):
        _fail("Invalid Excel workbook sheet declarations.")

    if not len(sheets_element):
        _fail("Excel workbook worksheet declarations missing.")

    if len(sheets_element) > CLIENT_WORKBOOK_MAX_SHEETS:
        _fail("Excel workbook worksheet limit exceeded.")

    permitted_relationships = {
        identifier: relationship["target"]
        for identifier, relationship
        in workbook_relationships.items()
        if (
            relationship["type"] == WORKSHEET_REL
            and relationship["mode"] == "Internal"
        )
    }

    sheets = []
    names = set()
    sheet_ids = set()
    relationship_ids = set()

    visible_count = 0

    for element in sheets_element:

        required = {
            "name",
            "sheetId",
            SHEET_ID_ATTRIBUTE,
        }

        attributes = set(element.attrib)

        if (
            element.tag != prefix + "sheet"
            or len(element)
            or (element.text or "").strip()
            or (element.tail or "").strip()
            or not required.issubset(attributes)
            or attributes - required - {"state"}
        ):
            _fail("Invalid Excel workbook sheet declarations.")

        name = element.attrib["name"]
        sheet_id = element.attrib["sheetId"]
        relationship_id = element.attrib[SHEET_ID_ATTRIBUTE]

        state = element.attrib.get("state", "visible")

        if (
            not name.strip()
            or len(name) > 31
            or name.startswith("'")
            or name.endswith("'")
            or any(
                char in name
                for char in (":", "/", chr(92), "?", "*", "[", "]")
            )
            or any(
                ord(char) < 32 or ord(char) == 127
                for char in name
            )
        ):
            _fail("Invalid Excel worksheet name.")

        if (
            re.fullmatch(r"[1-9][0-9]{0,9}", sheet_id) is None
            or int(sheet_id) > 4_294_967_295
        ):
            _fail("Invalid Excel worksheet identifier.")

        if (
            name.casefold() in names
            or sheet_id in sheet_ids
            or relationship_id in relationship_ids
        ):
            _fail("Duplicate Excel worksheet declaration.")

        if state not in {"visible", "hidden", "veryHidden"}:
            _fail("Invalid Excel worksheet state.")

        if relationship_id not in permitted_relationships:
            _fail("Excel worksheet relationship mismatch.")

        names.add(name.casefold())
        sheet_ids.add(sheet_id)
        relationship_ids.add(relationship_id)

        if state == "visible":
            visible_count += 1

        # Do not return worksheet names or uploaded cell values.
        sheets.append({
            "sheet_id": int(sheet_id),
            "relationship_id": relationship_id,
            "target": permitted_relationships[relationship_id],
            "state": state,
        })

    if not visible_count:
        _fail("Excel workbook has no visible worksheet.")

    if relationship_ids != set(permitted_relationships):
        _fail("Excel worksheet relationship coverage mismatch.")

    return sheets


def validate_client_xlsx_graph(payload):
    """Validate package integrity and workbook relationship consistency.

    No workbook is loaded and no external relationship is followed.
    Every worksheet is validated against workbook resources.
    Individual and aggregate worksheet budgets are mandatory.
    """

    try:

        result = validate_client_xlsx_package(payload)

        manifest = result["manifest"]
        effective_types = manifest["effective_types"]
        workbook_part = manifest["workbook_part"]

        _validate_fixed_parts(effective_types)

        relationship_parts = {
            name
            for name, content_type in effective_types.items()
            if (
                content_type == RELATIONSHIP_TYPE
                or name.casefold().endswith(".rels")
            )
        }

        required_parts = {
            ROOT_RELATIONSHIPS,
            relationship_part_name(workbook_part),
        }

        if not required_parts.issubset(relationship_parts):
            _fail("Required Excel relationship document missing.")

        relationship_inventory = {}
        referenced_targets = set()
        total_relationships = 0
        external_hyperlinks = 0

        with zipfile.ZipFile(io.BytesIO(payload), "r") as archive:

            for name in sorted(relationship_parts):

                document = _read_bounded_part(
                    archive,
                    name,
                    CLIENT_RELATIONSHIP_MAX_BYTES,
                    "Excel relationship document size limit exceeded.",
                )

                validated = (
                    validate_client_xlsx_relationship_document(
                        document,
                        name,
                        manifest,
                    )
                )

                source = validated["source"]

                if source in relationship_inventory:
                    _fail("Duplicate Excel relationship document.")

                relationship_inventory[source] = validated

                total_relationships += validated["declarations"]
                external_hyperlinks += (
                    validated["external_hyperlinks"]
                )

                if total_relationships > CLIENT_GRAPH_MAX_RELATIONSHIPS:
                    _fail("Excel package relationship limit exceeded.")

                for relationship in (
                    validated["relationships"].values()
                ):

                    if relationship["mode"] == "Internal":

                        target = relationship["target"]

                        if target in referenced_targets:
                            _fail("Duplicate Excel package component reference.")

                        referenced_targets.add(target)

            expected_targets = (
                set(effective_types) - relationship_parts
            )

            if referenced_targets != expected_targets:
                _fail("Excel package component coverage mismatch.")

            workbook_relationships = (
                relationship_inventory[workbook_part]["relationships"]
            )

            workbook_payload = _read_bounded_part(
                archive,
                workbook_part,
                CLIENT_WORKBOOK_MAX_BYTES,
                "Excel workbook metadata size limit exceeded.",
            )

            sheets = _validate_workbook_sheets(
                workbook_payload,
                workbook_relationships,
            )

            worksheet_targets = {
                sheet["target"] for sheet in sheets
            }

            declared_worksheets = {
                name
                for name, content_type in effective_types.items()
                if content_type == WORKSHEET_TYPE
            }

            if worksheet_targets != declared_worksheets:
                _fail("Excel worksheet component coverage mismatch.")

            for source, validated in relationship_inventory.items():

                if (
                    validated["role"] == "worksheet"
                    and source not in worksheet_targets
                ):
                    _fail("Unreferenced Excel worksheet relationship document.")


            workbook_metadata = (
                validate_client_xlsx_workbook_metadata(
                    workbook_payload
                )
            )

            if workbook_metadata["worksheet_count"] != len(sheets):
                _fail("Excel workbook metadata worksheet count mismatch.")

            active_index = workbook_metadata["active_sheet_index"]

            if (
                type(active_index) is not int
                or not 0 <= active_index < len(sheets)
            ):
                _fail("Excel workbook metadata active selection mismatch.")

            if sheets[active_index]["state"] != "visible":
                _fail("Excel workbook metadata active selection mismatch.")

            metadata = {}

            for part_name, limits in CLIENT_METADATA_PART_LIMITS.items():

                if part_name not in effective_types:
                    continue

                metadata_payload = _read_bounded_part(
                    archive,
                    part_name,
                    limits[1],
                    "Excel metadata document size limit exceeded.",
                )

                metadata[part_name] = (
                    validate_client_xlsx_metadata(
                        metadata_payload,
                        part_name,
                    )
                )

            styles = None

            if "xl/styles.xml" in effective_types:

                style_payload = _read_bounded_part(
                    archive,
                    "xl/styles.xml",
                    CLIENT_STYLE_MAX_BYTES,
                    "Excel stylesheet document size limit exceeded.",
                )

                styles = validate_client_xlsx_styles(
                    style_payload
                )

            shared_part = manifest["shared_strings_part"]

            shared_strings = None

            if shared_part is not None:

                shared_payload = _read_bounded_part(
                    archive,
                    shared_part,
                    CLIENT_SHARED_MAX_BYTES,
                    "Excel shared-string document size limit exceeded.",
                )

                shared_strings = (
                    validate_client_xlsx_shared_strings(
                        shared_payload
                    )
                )


            shared_lengths = (
                shared_strings["string_lengths"]
                if shared_strings is not None else ()
            )

            style_count = (
                styles["cell_style_count"]
                if styles is not None else 1
            )

            worksheet_inventory = {}

            worksheet_budget = ClientXlsxWorksheetBudget()

            for sheet in sheets:

                part_name = sheet["target"]

                worksheet_payload = _read_bounded_part(
                    archive,
                    part_name,
                    CLIENT_WORKSHEET_MAX_BYTES,
                    "Excel worksheet document size limit exceeded.",
                )

                inventory = validate_client_xlsx_worksheet(
                    worksheet_payload,
                    shared_string_lengths=shared_lengths,
                    cell_style_count=style_count,
                )

                worksheet_budget.add(inventory)

                worksheet_inventory[part_name] = inventory

                del worksheet_payload

            worksheet_totals = worksheet_budget.snapshot()

            if (
                worksheet_totals["worksheet_count"] != len(sheets)
                or set(worksheet_inventory) != worksheet_targets
            ):
                _fail("Excel worksheet validation coverage mismatch.")

            if shared_strings is not None:

                declared_count = shared_strings["declared_count"]

                if (
                    declared_count is not None
                    and declared_count
                    != worksheet_totals["shared_string_references"]
                ):
                    _fail("Excel shared-string reference count mismatch.")

        result["worksheet_inventory"] = worksheet_inventory
        result["worksheet_budget"] = worksheet_totals
        result["workbook_metadata"] = workbook_metadata
        result["metadata"] = metadata
        result["styles"] = styles
        result["shared_strings"] = shared_strings

        result["graph"] = {
            "relationship_documents": len(relationship_inventory),
            "relationships": total_relationships,
            "external_hyperlinks": external_hyperlinks,
            "worksheets": sheets,
        }

        return result

    except ClientXlsxGraphError:
        raise

    except (
        ClientXlsxPackageError,
        ClientXlsxRelationshipError,
        ClientXlsxSharedStringError,
        ClientXlsxStyleError,
        ClientXlsxMetadataError,
        ClientXlsxWorkbookError,
        ClientXlsxWorksheetError,
    ) as exc:

        raise ClientXlsxGraphError(str(exc)) from None

    except (
        zipfile.BadZipFile,
        ElementTree.ParseError,
        OSError,
        EOFError,
        KeyError,
        TypeError,
        ValueError,
    ):

        raise ClientXlsxGraphError(
            "Invalid Excel workbook data."
        ) from None
