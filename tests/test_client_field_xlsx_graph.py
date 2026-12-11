"""Permanent standalone workbook graph consistency tests."""

import importlib
import io
import sys
import types
import unittest
import zipfile

from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree


package_name = "_psp_standalone_graph_tests"

package = types.ModuleType(package_name)

package.__path__ = [
    str(Path(__file__).resolve().parents[1] / "services")
]

sys.modules[package_name] = package

try:

    guard = importlib.import_module(
        package_name + ".client_xlsx_graph"
    )

    rel = importlib.import_module(
        package_name + ".client_xlsx_relationships"
    )

    manifest = importlib.import_module(
        package_name + ".client_xlsx_manifest"
    )

finally:

    for name in tuple(sys.modules):

        if (
            name == package_name
            or name.startswith(package_name + ".")
        ):
            del sys.modules[name]


ROOT = "_rels/.rels"
WORKBOOK = "xl/workbook.xml"
WORKBOOK_RELS = "xl/_rels/workbook.xml.rels"
SHEET1 = "xl/worksheets/sheet1.xml"
SHEET2 = "xl/worksheets/sheet2.xml"
SHEET_RELS = "xl/worksheets/_rels/sheet1.xml.rels"


def relationship(identifier, kind, target, mode=None):

    attributes = {
        "Id": identifier,
        "Type": kind,
        "Target": target,
    }

    if mode is not None:
        attributes["TargetMode"] = mode

    return attributes


def relationships(*declarations):

    root = ElementTree.Element(
        "Relationships",
        {"xmlns": rel.PACKAGE_REL_NS},
    )

    for attributes in declarations:

        ElementTree.SubElement(
            root, "Relationship", attributes
        )

    return ElementTree.tostring(root, encoding="utf-8")


def sheet(name, identifier, relationship_id, state="visible"):

    return {
        "name": name,
        "sheetId": identifier,
        "r:id": relationship_id,
        "state": state,
    }


def workbook_document(*declarations):

    root = ElementTree.Element(
        "workbook",
        {
            "xmlns": guard.SHEET_NS,
            "xmlns:r": guard.DOCUMENT_REL_NS,
        },
    )

    sheets = ElementTree.SubElement(root, "sheets")

    for attributes in declarations:

        ElementTree.SubElement(
            sheets, "sheet", attributes
        )

    return ElementTree.tostring(root, encoding="utf-8")


def fixture():

    entries = {
        ROOT: relationships(
            relationship(
                "rId1", rel.OFFICE_DOCUMENT_REL, WORKBOOK
            ),
        ),
        WORKBOOK: workbook_document(
            sheet("Synthetic Clients", "1", "rId1"),
            sheet("Additional Data", "2", "rId2"),
        ),
        WORKBOOK_RELS: relationships(
            relationship(
                "rId1",
                rel.WORKSHEET_REL,
                "worksheets/sheet1.xml",
            ),
            relationship(
                "rId2",
                rel.WORKSHEET_REL,
                "/" + SHEET2,
            ),
        ),
        SHEET1: (
            f'<worksheet xmlns="{guard.SHEET_NS}"><sheetData/></worksheet>'
        ).encode("utf-8"),
        SHEET2: (
            f'<worksheet xmlns="{guard.SHEET_NS}"><sheetData/></worksheet>'
        ).encode("utf-8"),
    }

    types = {
        WORKBOOK: manifest.WORKBOOK_TYPE,
        SHEET1: rel.WORKSHEET_TYPE,
        SHEET2: rel.WORKSHEET_TYPE,
    }

    return entries, types


def package_bytes(entries, content_types):

    root = ElementTree.Element(
        "Types",
        {"xmlns": manifest.CONTENT_TYPES_NS},
    )

    for extension, content_type in (
        ("xml", "application/xml"),
        ("rels", manifest.RELATIONSHIP_TYPE),
    ):

        ElementTree.SubElement(
            root,
            "Default",
            {
                "Extension": extension,
                "ContentType": content_type,
            },
        )

    for name, content_type in content_types.items():

        ElementTree.SubElement(
            root,
            "Override",
            {
                "PartName": "/" + name,
                "ContentType": content_type,
            },
        )

    output = io.BytesIO()

    with zipfile.ZipFile(
        output,
        "w",
        compression=zipfile.ZIP_DEFLATED,
    ) as archive:

        archive.writestr(
            "[Content_Types].xml",
            ElementTree.tostring(
                root, encoding="utf-8"
            ),
        )

        for name, document in entries.items():
            archive.writestr(name, document)

    return output.getvalue()


class ClientXlsxGraphTests(unittest.TestCase):

    def validate(self, entries, types):

        return guard.validate_client_xlsx_graph(
            package_bytes(entries, types)
        )

    def reject(self, entries, types, expected):

        with self.assertRaises(
            guard.ClientXlsxGraphError
        ) as raised:

            self.validate(entries, types)

        self.assertEqual(
            str(raised.exception),
            expected,
        )

    def test_valid_multi_sheet_graph(self):

        entries, types = fixture()

        result = self.validate(entries, types)

        graph = result["graph"]

        self.assertEqual(
            graph["relationship_documents"], 2
        )

        self.assertEqual(graph["relationships"], 3)

        self.assertEqual(
            [item["target"] for item in graph["worksheets"]],
            [SHEET1, SHEET2],
        )

        self.assertNotIn(
            "name", graph["worksheets"][0]
        )

    def test_required_relationship_documents(self):

        for missing in (ROOT, WORKBOOK_RELS):

            with self.subTest(missing=missing):

                entries, types = fixture()

                del entries[missing]

                self.reject(
                    entries,
                    types,
                    "Required Excel relationship document missing.",
                )

    def test_all_relationship_documents_validated(self):

        entries, types = fixture()

        entries[SHEET_RELS] = (
            b'<Relationships xmlns="urn:wrong"/>'
        )

        self.reject(
            entries,
            types,
            "Invalid Excel relationship structure.",
        )

    def test_unknown_sheet_relationship(self):

        entries, types = fixture()

        entries[WORKBOOK] = workbook_document(
            sheet("Synthetic Clients", "1", "unknown"),
            sheet("Additional Data", "2", "rId2"),
        )

        self.reject(
            entries,
            types,
            "Excel worksheet relationship mismatch.",
        )

    def test_duplicate_sheet_declarations(self):

        cases = (
            sheet("synthetic clients", "2", "rId2"),
            sheet("Additional Data", "1", "rId2"),
            sheet("Additional Data", "2", "rId1"),
        )

        for duplicate in cases:

            entries, types = fixture()

            entries[WORKBOOK] = workbook_document(
                sheet("Synthetic Clients", "1", "rId1"),
                duplicate,
            )

            self.reject(
                entries,
                types,
                "Duplicate Excel worksheet declaration.",
            )

    def test_complete_package_and_sheet_coverage(self):

        entries, types = fixture()

        entries["xl/unreferenced.xml"] = b"<root/>"

        self.reject(
            entries,
            types,
            "Excel package component coverage mismatch.",
        )

        entries, types = fixture()

        entries[WORKBOOK] = workbook_document(
            sheet("Synthetic Clients", "1", "rId1"),
        )

        self.reject(
            entries,
            types,
            "Excel worksheet relationship coverage mismatch.",
        )

    def test_fixed_path_component_consistency(self):

        entries, types = fixture()

        entries["xl/alternate-style.xml"] = b"<styleSheet/>"

        types["xl/alternate-style.xml"] = rel.STYLES_TYPE

        self.reject(
            entries,
            types,
            "Invalid Excel fixed-path component.",
        )

        entries, types = fixture()

        entries["xl/styles.xml"] = b"<root/>"

        self.reject(
            entries,
            types,
            "Invalid Excel fixed-path component.",
        )

        entries, types = fixture()

        entries["xl/styles.xml"] = b"<styleSheet/>"
        types["xl/styles.xml"] = rel.STYLES_TYPE

        entries[WORKBOOK_RELS] = relationships(
            relationship(
                "rId1", rel.WORKSHEET_REL,
                "worksheets/sheet1.xml",
            ),
            relationship(
                "rId2", rel.WORKSHEET_REL,
                "worksheets/sheet2.xml",
            ),
            relationship(
                "rId3", rel.STYLES_REL, "styles.xml"
            ),
        )

        self.assertIn("xl/styles.xml", entries)
        self.assertEqual(types["xl/styles.xml"], rel.STYLES_TYPE)
        entries["xl/styles.xml"] = _minimal_stylesheet()
        for part_name, content in _metadata_documents().items():
            if part_name in entries:
                self.assertEqual(
                    types[part_name],
                    guard.FIXED_PART_TYPES[part_name],
                )
                entries[part_name] = content
        self.validate(entries, types)

    def test_workbook_root_and_sheet_state(self):

        entries, types = fixture()

        entries[WORKBOOK] = b"<workbook/>"

        self.reject(
            entries,
            types,
            "Invalid Excel workbook document root.",
        )

        entries, types = fixture()

        entries[WORKBOOK] = workbook_document(
            sheet("Synthetic Clients", "1", "rId1", "hidden"),
            sheet("Additional Data", "2", "rId2", "veryHidden"),
        )

        self.reject(
            entries,
            types,
            "Excel workbook has no visible worksheet.",
        )

    def test_restricted_hyperlink_metadata(self):

        entries, types = fixture()

        entries[SHEET_RELS] = relationships(
            relationship(
                "rId1",
                rel.HYPERLINK_REL,
                "https://example.invalid/synthetic",
                "External",
            ),
        )

        result = self.validate(entries, types)

        self.assertEqual(
            result["graph"]["external_hyperlinks"], 1
        )

        self.assertNotIn(
            "example.invalid", repr(result)
        )

    def test_workbook_graph_resource_limits(self):

        cases = (
            (
                "CLIENT_WORKBOOK_MAX_BYTES",
                8,
                "Excel workbook metadata size limit exceeded.",
            ),
            (
                "CLIENT_WORKBOOK_MAX_ELEMENTS",
                3,
                "Excel workbook metadata element limit exceeded.",
            ),
            (
                "CLIENT_WORKBOOK_MAX_SHEETS",
                1,
                "Excel workbook worksheet limit exceeded.",
            ),
            (
                "CLIENT_GRAPH_MAX_RELATIONSHIPS",
                2,
                "Excel package relationship limit exceeded.",
            ),
        )

        for setting, value, expected in cases:

            with self.subTest(setting=setting):

                entries, types = fixture()

                with patch.object(guard, setting, value):

                    self.reject(
                        entries, types, expected
                    )



    def _shared_fixture(
        self,
        content=None,
        shared_part="xl/sharedStrings.xml",
    ):

        entries, types = fixture()

        if content is None:

            content = (
                f'<sst xmlns="{guard.SHEET_NS}" '
                'count="4" uniqueCount="3">'
                '<si><t>000001</t></si>'
                '<si><r><t>Peach</t></r>'
                '<r><t> Suite</t></r></si>'
                '<si><t/></si>'
                '</sst>'
            ).encode("utf-8")

            # Match the declared four references across both worksheets.
            entries[SHEET1] = (
                f'<worksheet xmlns="{guard.SHEET_NS}">'
                '<sheetData><row>'
                '<c t="s"><v>0</v></c>'
                '<c t="s"><v>1</v></c>'
                '</row></sheetData></worksheet>'
            ).encode("utf-8")

            entries[SHEET2] = (
                f'<worksheet xmlns="{guard.SHEET_NS}">'
                '<sheetData><row>'
                '<c t="s"><v>2</v></c>'
                '<c t="s"><v>0</v></c>'
                '</row></sheetData></worksheet>'
            ).encode("utf-8")

        entries[shared_part] = content

        types[shared_part] = manifest.SHARED_STRINGS_TYPE

        entries[WORKBOOK_RELS] = relationships(
            relationship(
                "rId1",
                rel.WORKSHEET_REL,
                "worksheets/sheet1.xml",
            ),
            relationship(
                "rId2",
                rel.WORKSHEET_REL,
                "/" + SHEET2,
            ),
            relationship(
                "rId3",
                rel.SHARED_STRINGS_REL,
                "/" + shared_part,
            ),
        )

        return entries, types

    def test_shared_string_table_optional(self):

        entries, types = fixture()

        with patch.object(
            guard,
            "validate_client_xlsx_shared_strings",
        ) as validator:

            result = self.validate(entries, types)

        self.assertIsNone(result["shared_strings"])
        validator.assert_not_called()

    def test_shared_string_inventory_returned(self):

        entries, types = self._shared_fixture()

        result = self.validate(entries, types)

        inventory = result["shared_strings"]

        self.assertEqual(inventory["entries"], 3)
        self.assertEqual(inventory["characters"], 17)

        self.assertEqual(
            inventory["string_lengths"],
            (6, 11, 0),
        )

        self.assertEqual(
            inventory["declared_count"], 4
        )

        self.assertEqual(
            inventory["declared_unique_count"], 3
        )

        self.assertNotIn("000001", repr(result))
        self.assertNotIn("Peach Suite", repr(result))

    def test_manifest_selected_shared_string_part(self):

        entries, types = self._shared_fixture(
            shared_part="xl/synthetic-strings.xml"
        )

        result = self.validate(entries, types)

        self.assertEqual(
            result["manifest"]["shared_strings_part"],
            "xl/synthetic-strings.xml",
        )

        self.assertEqual(
            result["shared_strings"]["entries"],
            3,
        )

    def test_invalid_shared_string_table_rejected(self):

        cases = (
            (
                '<sst xmlns="urn:wrong"/>',
                "Invalid Excel shared-string document root.",
            ),
            (
                f'<sst xmlns="{guard.SHEET_NS}" '
                'uniqueCount="2">'
                '<si><t>abc</t></si></sst>',
                "Excel shared-string unique count mismatch.",
            ),
            (
                f'<sst xmlns="{guard.SHEET_NS}" '
                'count="invalid"/>',
                "Invalid Excel shared-string count declaration.",
            ),
        )

        for content, expected in cases:

            with self.subTest(expected=expected):

                entries, types = self._shared_fixture(
                    content.encode("utf-8")
                )

                self.reject(
                    entries, types, expected
                )

    def test_shared_string_size_checked_before_semantics(self):

        entries, types = self._shared_fixture()

        with patch.object(
            guard,
            "CLIENT_SHARED_MAX_BYTES",
            8,
        ), patch.object(
            guard,
            "validate_client_xlsx_shared_strings",
        ) as validator:

            self.reject(
                entries,
                types,
                "Excel shared-string document size limit exceeded.",
            )

            validator.assert_not_called()

    def test_invalid_xml_precedes_shared_string_semantics(self):

        entries, types = self._shared_fixture(
            b"<sst>"
        )

        with patch.object(
            guard,
            "validate_client_xlsx_shared_strings",
        ) as validator:

            self.reject(
                entries,
                types,
                "Invalid Excel XML document.",
            )

            validator.assert_not_called()

    def test_relationship_validation_precedes_shared_strings(self):

        entries, types = self._shared_fixture()

        original_entries, _ = fixture()

        entries[WORKBOOK_RELS] = (
            original_entries[WORKBOOK_RELS]
        )

        with patch.object(
            guard,
            "validate_client_xlsx_shared_strings",
        ) as validator:

            self.reject(
                entries,
                types,
                "Excel shared-string relationship mismatch.",
            )

            validator.assert_not_called()

    def test_shared_string_error_translation(self):

        entries, types = self._shared_fixture()

        with patch.object(
            guard,
            "validate_client_xlsx_shared_strings",
            side_effect=guard.ClientXlsxSharedStringError(
                "Synthetic shared-string rejection."
            ),
        ) as validator:

            self.reject(
                entries,
                types,
                "Synthetic shared-string rejection.",
            )

            validator.assert_called_once()


    def _stylesheet_fixture(self, content=None):

        entries, types = fixture()

        if content is None:
            content = _minimal_stylesheet()

        entries["xl/styles.xml"] = content

        types["xl/styles.xml"] = rel.STYLES_TYPE

        entries[WORKBOOK_RELS] = relationships(
            relationship(
                "rId1",
                rel.WORKSHEET_REL,
                "worksheets/sheet1.xml",
            ),
            relationship(
                "rId2",
                rel.WORKSHEET_REL,
                "/" + SHEET2,
            ),
            relationship(
                "rId3",
                rel.STYLES_REL,
                "styles.xml",
            ),
        )

        return entries, types

    def test_stylesheet_optional(self):

        entries, types = fixture()

        with patch.object(
            guard, "validate_client_xlsx_styles"
        ) as validator:

            result = self.validate(entries, types)

        self.assertIsNone(result["styles"])
        validator.assert_not_called()

    def test_stylesheet_inventory_returned(self):

        entries, types = self._stylesheet_fixture()

        result = self.validate(entries, types)

        inventory = result["styles"]

        self.assertEqual(
            inventory["cell_style_count"], 2
        )

        self.assertEqual(
            inventory["base_style_count"], 1
        )

        self.assertEqual(
            inventory["custom_number_format_count"], 1
        )

        self.assertEqual(
            inventory["collections"]["fonts"], 1
        )

        self.assertNotIn("yyyy-mm-dd", repr(result))
        self.assertNotIn("Normal", repr(result))

    def test_invalid_stylesheet_root_rejected(self):

        entries, types = self._stylesheet_fixture(
            b'<styleSheet xmlns="urn:wrong"/>'
        )

        self.reject(
            entries,
            types,
            "Invalid Excel stylesheet document root.",
        )

    def test_invalid_stylesheet_references_rejected(self):

        content = _minimal_stylesheet().replace(
            b'fontId="0"',
            b'fontId="-1"',
            1,
        )

        entries, types = self._stylesheet_fixture(
            content
        )

        self.reject(
            entries,
            types,
            "Invalid Excel stylesheet reference.",
        )

    def test_stylesheet_size_checked_before_semantics(self):

        entries, types = self._stylesheet_fixture()

        with patch.object(
            guard, "CLIENT_STYLE_MAX_BYTES", 8
        ), patch.object(
            guard, "validate_client_xlsx_styles"
        ) as validator:

            self.reject(
                entries,
                types,
                "Excel stylesheet document size limit exceeded.",
            )

            validator.assert_not_called()

    def test_invalid_xml_precedes_stylesheet_semantics(self):

        entries, types = self._stylesheet_fixture(
            b"<styleSheet>"
        )

        with patch.object(
            guard, "validate_client_xlsx_styles"
        ) as validator:

            self.reject(
                entries,
                types,
                "Invalid Excel XML document.",
            )

            validator.assert_not_called()

    def test_relationship_validation_precedes_stylesheet(self):

        entries, types = self._stylesheet_fixture()

        original_entries, _ = fixture()

        entries[WORKBOOK_RELS] = (
            original_entries[WORKBOOK_RELS]
        )

        with patch.object(
            guard, "validate_client_xlsx_styles"
        ) as validator:

            with self.assertRaises(
                guard.ClientXlsxGraphError
            ):

                self.validate(entries, types)

            validator.assert_not_called()

    def test_stylesheet_error_translation(self):

        entries, types = self._stylesheet_fixture()

        with patch.object(
            guard,
            "validate_client_xlsx_styles",
            side_effect=guard.ClientXlsxStyleError(
                "Synthetic stylesheet rejection."
            ),
        ) as validator:

            self.reject(
                entries,
                types,
                "Synthetic stylesheet rejection.",
            )

            validator.assert_called_once()


    def _metadata_fixture(self, selected=None):

        from xml.etree import ElementTree

        entries, types = fixture()
        documents = _metadata_documents()

        if selected is None:
            selected = tuple(documents)

        relationship_definitions = {
            "docProps/core.xml": (
                "_rels/.rels",
                rel.CORE_PROPERTIES_REL,
                rel.CORE_PROPERTIES_TYPE,
            ),
            "docProps/app.xml": (
                "_rels/.rels",
                rel.EXTENDED_PROPERTIES_REL,
                rel.EXTENDED_PROPERTIES_TYPE,
            ),
            "docProps/custom.xml": (
                "_rels/.rels",
                rel.CUSTOM_PROPERTIES_REL,
                rel.CUSTOM_PROPERTIES_TYPE,
            ),
            "xl/theme/theme1.xml": (
                WORKBOOK_RELS,
                rel.THEME_REL,
                rel.THEME_TYPE,
            ),
        }

        for index, part_name in enumerate(selected):

            rel_part, rel_type, content_type = (
                relationship_definitions[part_name]
            )

            entries[part_name] = documents[part_name]
            types[part_name] = content_type

            root = ElementTree.fromstring(entries[rel_part])

            ElementTree.SubElement(
                root,
                "{" + rel.PACKAGE_REL_NS + "}Relationship",
                {
                    "Id": f"rIdSyntheticMetadata{index}",
                    "Type": rel_type,
                    "Target": "/" + part_name,
                },
            )

            entries[rel_part] = ElementTree.tostring(
                root, encoding="utf-8"
            )

        return entries, types

    def test_metadata_parts_optional(self):

        entries, types = fixture()

        with patch.object(
            guard, "validate_client_xlsx_metadata"
        ) as validator:

            result = self.validate(entries, types)

        self.assertEqual(result["metadata"], {})
        validator.assert_not_called()

    def test_all_metadata_parts_validated(self):

        entries, types = self._metadata_fixture()

        result = self.validate(entries, types)
        inventory = result["metadata"]

        self.assertEqual(
            set(inventory),
            set(_metadata_documents()),
        )

        self.assertEqual(
            inventory["docProps/core.xml"]["property_count"],
            1,
        )

        self.assertEqual(
            inventory["docProps/custom.xml"]["property_count"],
            1,
        )

        self.assertIsNone(
            inventory["xl/theme/theme1.xml"]["property_count"]
        )

        self.assertNotIn(
            "Synthetic property value", repr(result)
        )

        self.assertNotIn(
            "Synthetic metadata title", repr(result)
        )

    def test_individual_metadata_parts_supported(self):

        for part_name in _metadata_documents():

            with self.subTest(part=part_name):

                entries, types = self._metadata_fixture(
                    (part_name,)
                )

                result = self.validate(entries, types)

                self.assertEqual(
                    set(result["metadata"]), {part_name}
                )

    def test_invalid_metadata_roots_rejected(self):

        for part_name in _metadata_documents():

            with self.subTest(part=part_name):

                entries, types = self._metadata_fixture(
                    (part_name,)
                )

                entries[part_name] = b"<unexpected/>"

                self.reject(
                    entries, types,
                    "Invalid Excel metadata document root.",
                )

    def test_metadata_sizes_checked_before_semantics(self):

        for part_name in _metadata_documents():

            with self.subTest(part=part_name):

                entries, types = self._metadata_fixture(
                    (part_name,)
                )

                root, _, elements, chars = (
                    guard.CLIENT_METADATA_PART_LIMITS[part_name]
                )

                with patch.dict(
                    guard.CLIENT_METADATA_PART_LIMITS,
                    {part_name: (root, 8, elements, chars)},
                ), patch.object(
                    guard, "validate_client_xlsx_metadata"
                ) as validator:

                    self.reject(
                        entries, types,
                        "Excel metadata document size limit exceeded.",
                    )

                    validator.assert_not_called()

    def test_invalid_xml_precedes_metadata_semantics(self):

        entries, types = self._metadata_fixture(
            ("docProps/core.xml",)
        )

        entries["docProps/core.xml"] = b"<invalid>"

        with patch.object(
            guard, "validate_client_xlsx_metadata"
        ) as validator:

            self.reject(
                entries, types,
                "Invalid Excel XML document.",
            )

            validator.assert_not_called()

    def test_relationship_validation_precedes_metadata(self):

        entries, types = self._metadata_fixture(
            ("docProps/core.xml",)
        )

        original_entries, _ = fixture()

        entries["_rels/.rels"] = (
            original_entries["_rels/.rels"]
        )

        with patch.object(
            guard, "validate_client_xlsx_metadata"
        ) as validator:

            with self.assertRaises(
                guard.ClientXlsxGraphError
            ):

                self.validate(entries, types)

            validator.assert_not_called()

    def test_metadata_error_translation(self):

        entries, types = self._metadata_fixture(
            ("docProps/custom.xml",)
        )

        with patch.object(
            guard,
            "validate_client_xlsx_metadata",
            side_effect=guard.ClientXlsxMetadataError(
                "Synthetic metadata rejection."
            ),
        ) as validator:

            self.reject(
                entries, types,
                "Synthetic metadata rejection.",
            )

            validator.assert_called_once()


    def _workbook_metadata_fixture(self, active=None):

        from xml.etree import ElementTree

        entries, types = fixture()

        workbook_parts = [
            part_name
            for part_name, content_type in types.items()
            if content_type == manifest.WORKBOOK_TYPE
        ]

        self.assertEqual(len(workbook_parts), 1)

        part = workbook_parts[0]
        root = ElementTree.fromstring(entries[part])
        prefix = "{" + guard.SHEET_NS + "}"

        sheets = root.find(prefix + "sheets")

        self.assertIsNotNone(sheets)
        self.assertEqual(len(sheets), 2)

        for sheet in sheets:
            sheet.set("state", "visible")

        for name in ("bookViews", "workbookPr", "definedNames"):

            existing = root.find(prefix + name)

            if existing is not None:
                root.remove(existing)

        if active is not None:

            views = ElementTree.Element(prefix + "bookViews")

            ElementTree.SubElement(
                views,
                prefix + "workbookView",
                {"activeTab": active, "firstSheet": "0"},
            )

            root.insert(0, views)

        return entries, types, part, root, prefix

    def _serialize_workbook_metadata(self, entries, part, root):

        from xml.etree import ElementTree

        entries[part] = ElementTree.tostring(
            root, encoding="utf-8"
        )

    def test_workbook_metadata_default_selection(self):

        entries, types, part, root, prefix = (
            self._workbook_metadata_fixture()
        )

        self._serialize_workbook_metadata(entries, part, root)

        result = self.validate(entries, types)
        inventory = result["workbook_metadata"]

        self.assertEqual(inventory["active_sheet_index"], 0)
        self.assertEqual(inventory["worksheet_count"], 2)
        self.assertFalse(inventory["date1904"])

    def test_workbook_metadata_nonfirst_selection(self):

        entries, types, part, root, prefix = (
            self._workbook_metadata_fixture("1")
        )

        self._serialize_workbook_metadata(entries, part, root)

        result = self.validate(entries, types)

        index = result["workbook_metadata"]["active_sheet_index"]

        self.assertEqual(index, 1)

        self.assertEqual(
            result["graph"]["worksheets"][index]["state"],
            "visible",
        )

        self.assertEqual(
            result["graph"]["worksheets"][index]["target"],
            SHEET2,
        )

    def test_workbook_metadata_invalid_active_indexes(self):

        for value in ("-1", "2", "invalid", "1.5"):

            with self.subTest(value=value):

                entries, types, part, root, prefix = (
                    self._workbook_metadata_fixture(value)
                )

                self._serialize_workbook_metadata(
                    entries, part, root
                )

                self.reject(
                    entries, types,
                    "Invalid Excel active worksheet index.",
                )

    def test_workbook_metadata_hidden_active_sheet(self):

        for state in ("hidden", "veryHidden"):

            with self.subTest(state=state):

                entries, types, part, root, prefix = (
                    self._workbook_metadata_fixture("1")
                )

                root.find(prefix + "sheets")[1].set(
                    "state", state
                )

                self._serialize_workbook_metadata(
                    entries, part, root
                )

                self.reject(
                    entries, types,
                    "Excel active worksheet is not visible.",
                )

    def test_workbook_metadata_conflicting_views(self):

        from xml.etree import ElementTree

        entries, types, part, root, prefix = (
            self._workbook_metadata_fixture("1")
        )

        ElementTree.SubElement(
            root.find(prefix + "bookViews"),
            prefix + "workbookView",
            {"activeTab": "0"},
        )

        self._serialize_workbook_metadata(entries, part, root)

        self.reject(
            entries, types,
            "Conflicting Excel active worksheet declarations.",
        )

    def test_workbook_metadata_date_systems(self):

        from xml.etree import ElementTree

        for declaration, expected in (
            ("0", False),
            ("1", True),
            ("false", False),
            ("true", True),
        ):

            with self.subTest(declaration=declaration):

                entries, types, part, root, prefix = (
                    self._workbook_metadata_fixture("0")
                )

                properties = ElementTree.Element(
                    prefix + "workbookPr",
                    {"date1904": declaration},
                )

                root.insert(0, properties)

                self._serialize_workbook_metadata(
                    entries, part, root
                )

                result = self.validate(entries, types)

                self.assertIs(
                    result["workbook_metadata"]["date1904"],
                    expected,
                )

        properties.set("date1904", "invalid")

        self._serialize_workbook_metadata(entries, part, root)

        self.reject(
            entries, types,
            "Invalid Excel workbook date system.",
        )

    def test_workbook_metadata_defined_name_scope(self):

        from xml.etree import ElementTree

        entries, types, part, root, prefix = (
            self._workbook_metadata_fixture()
        )

        definitions = ElementTree.SubElement(
            root, prefix + "definedNames"
        )

        item = ElementTree.SubElement(
            definitions,
            prefix + "definedName",
            {"name": "SyntheticDefinition", "localSheetId": "1"},
        )

        item.text = "SyntheticSheet!$A$1"

        self._serialize_workbook_metadata(entries, part, root)

        result = self.validate(entries, types)

        self.assertEqual(
            result["workbook_metadata"]["local_defined_name_count"],
            1,
        )

        self.assertNotIn(
            "SyntheticDefinition",
            repr(result["workbook_metadata"]),
        )

        self.assertNotIn(
            "SyntheticSheet!",
            repr(result["workbook_metadata"]),
        )

        item.set("localSheetId", "-1")

        self._serialize_workbook_metadata(entries, part, root)

        self.reject(
            entries, types,
            "Invalid Excel defined-name worksheet scope.",
        )

    def test_workbook_metadata_duplicate_names(self):

        from xml.etree import ElementTree

        entries, types, part, root, prefix = (
            self._workbook_metadata_fixture()
        )

        definitions = ElementTree.SubElement(
            root, prefix + "definedNames"
        )

        for name in ("SyntheticName", "syntheticname"):

            item = ElementTree.SubElement(
                definitions,
                prefix + "definedName",
                {"name": name, "localSheetId": "0"},
            )

            item.text = "SyntheticSheet!$A$1"

        self._serialize_workbook_metadata(entries, part, root)

        self.reject(
            entries, types,
            "Duplicate Excel defined-name declaration.",
        )

    def test_workbook_metadata_graph_consistency(self):

        entries, types, part, root, prefix = (
            self._workbook_metadata_fixture("0")
        )

        self._serialize_workbook_metadata(entries, part, root)

        for metadata, expected in (
            (
                {"worksheet_count": 3, "active_sheet_index": 0},
                "Excel workbook metadata worksheet count mismatch.",
            ),
            (
                {"worksheet_count": 2, "active_sheet_index": -1},
                "Excel workbook metadata active selection mismatch.",
            ),
            (
                {"worksheet_count": 2, "active_sheet_index": 2},
                "Excel workbook metadata active selection mismatch.",
            ),
            (
                {"worksheet_count": 2, "active_sheet_index": True},
                "Excel workbook metadata active selection mismatch.",
            ),
        ):

            with self.subTest(metadata=metadata):

                with patch.object(
                    guard,
                    "validate_client_xlsx_workbook_metadata",
                    return_value=metadata,
                ):

                    self.reject(entries, types, expected)

        root.find(prefix + "sheets")[1].set("state", "hidden")

        self._serialize_workbook_metadata(entries, part, root)

        with patch.object(
            guard,
            "validate_client_xlsx_workbook_metadata",
            return_value={
                "worksheet_count": 2,
                "active_sheet_index": 1,
            },
        ):

            self.reject(
                entries, types,
                "Excel workbook metadata active selection mismatch.",
            )

    def test_workbook_metadata_error_translation(self):

        entries, types, part, root, prefix = (
            self._workbook_metadata_fixture()
        )

        self._serialize_workbook_metadata(entries, part, root)

        with patch.object(
            guard,
            "validate_client_xlsx_workbook_metadata",
            side_effect=guard.ClientXlsxWorkbookError(
                "Synthetic workbook metadata rejection."
            ),
        ) as validator:

            self.reject(
                entries, types,
                "Synthetic workbook metadata rejection.",
            )

            validator.assert_called_once()


    def _worksheet_document(self, body):

        return (
            f'<worksheet xmlns="{guard.SHEET_NS}">'
            + body
            + '</worksheet>'
        ).encode("utf-8")

    def test_all_worksheet_documents_validated(self):

        entries, types = fixture()

        entries[SHEET1] = self._worksheet_document(
            '<dimension ref="A1:B2"/>'
            '<sheetData>'
            '<row r="1"><c r="A1" t="str">'
            '<v>Reference</v></c></row>'
            '<row r="2"><c r="B2"><v>125.75</v></c></row>'
            '</sheetData>'
        )

        entries[SHEET2] = self._worksheet_document(
            '<sheetData><row><c t="inlineStr">'
            '<is><t>Synthetic Client</t></is>'
            '</c></row></sheetData>'
        )

        with patch.object(
            guard,
            "validate_client_xlsx_worksheet",
            wraps=guard.validate_client_xlsx_worksheet,
        ) as validator:

            result = self.validate(entries, types)

            self.assertEqual(validator.call_count, 2)

        inventory = result["worksheet_inventory"]
        totals = result["worksheet_budget"]

        self.assertEqual(set(inventory), {SHEET1, SHEET2})

        self.assertEqual(
            inventory[SHEET1]["materialization_cells"], 4
        )

        self.assertEqual(
            inventory[SHEET2]["materialization_cells"], 1
        )

        self.assertEqual(totals["worksheet_count"], 2)
        self.assertEqual(totals["materialization_rows"], 3)
        self.assertEqual(totals["materialization_cells"], 5)
        self.assertEqual(totals["cell_count"], 3)

        self.assertNotIn("Synthetic Client", repr(result))
        self.assertNotIn("125.75", repr(result))

    def test_invalid_worksheet_structure_rejected(self):

        entries, types = fixture()

        entries[SHEET1] = self._worksheet_document("")

        self.reject(
            entries,
            types,
            "Excel worksheet data collection missing.",
        )

    def test_inactive_and_hidden_worksheets_validated(self):

        for state in ("visible", "hidden", "veryHidden"):

            with self.subTest(state=state):

                entries, types = fixture()

                entries[WORKBOOK] = workbook_document(
                    sheet("Synthetic Clients", "1", "rId1"),
                    sheet("Additional Data", "2", "rId2", state),
                )

                entries[SHEET2] = self._worksheet_document("")

                self.reject(
                    entries,
                    types,
                    "Excel worksheet data collection missing.",
                )

    def test_worksheet_size_checked_before_semantics(self):

        entries, types = fixture()

        with patch.object(
            guard, "CLIENT_WORKSHEET_MAX_BYTES", 8
        ), patch.object(
            guard, "validate_client_xlsx_worksheet"
        ) as validator:

            self.reject(
                entries,
                types,
                "Excel worksheet document size limit exceeded.",
            )

            validator.assert_not_called()

    def test_invalid_xml_precedes_worksheet_semantics(self):

        entries, types = fixture()

        entries[SHEET2] = b"<worksheet>"

        with patch.object(
            guard, "validate_client_xlsx_worksheet"
        ) as validator:

            self.reject(
                entries,
                types,
                "Invalid Excel XML document.",
            )

            validator.assert_not_called()

    def test_worksheet_shared_string_references_integrated(self):

        entries, types = self._shared_fixture()

        result = self.validate(entries, types)

        totals = result["worksheet_budget"]

        self.assertEqual(totals["shared_string_references"], 4)
        self.assertEqual(totals["expanded_text_characters"], 23)

        entries[SHEET2] = self._worksheet_document(
            '<sheetData><row>'
            '<c t="s"><v>3</v></c>'
            '</row></sheetData>'
        )

        self.reject(
            entries,
            types,
            "Invalid Excel worksheet shared-string reference.",
        )

        entries, types = fixture()

        entries[SHEET1] = self._worksheet_document(
            '<sheetData><row>'
            '<c t="s"><v>0</v></c>'
            '</row></sheetData>'
        )

        self.reject(
            entries,
            types,
            "Invalid Excel worksheet shared-string reference.",
        )

    def test_shared_string_reference_count_reconciled(self):

        entries, types = self._shared_fixture()

        part = "xl/sharedStrings.xml"

        original = entries[part]

        self.assertEqual(original.count(b'count="4"'), 1)

        for replacement in (b'count="3"', b'count="5"'):

            with self.subTest(replacement=replacement):

                entries[part] = original.replace(
                    b'count="4"', replacement, 1
                )

                self.reject(
                    entries,
                    types,
                    "Excel shared-string reference count mismatch.",
                )

        entries[part] = original.replace(b'count="4" ', b"", 1)

        result = self.validate(entries, types)

        self.assertIsNone(
            result["shared_strings"]["declared_count"]
        )

        self.assertEqual(
            result["worksheet_budget"]["shared_string_references"],
            4,
        )

    def test_worksheet_style_references_integrated(self):

        entries, types = self._stylesheet_fixture()

        entries[SHEET1] = self._worksheet_document(
            '<sheetData><row><c s="1">'
            '<v>45000</v></c></row></sheetData>'
        )

        result = self.validate(entries, types)

        self.assertEqual(
            result["worksheet_inventory"][SHEET1]["max_style_index"],
            1,
        )

        entries[SHEET1] = self._worksheet_document(
            '<sheetData><row><c s="2"/>'
            '</row></sheetData>'
        )

        self.reject(
            entries,
            types,
            "Invalid Excel worksheet cell style reference.",
        )

        entries, types = fixture()

        entries[SHEET1] = self._worksheet_document(
            '<sheetData><row><c s="1"/>'
            '</row></sheetData>'
        )

        self.reject(
            entries,
            types,
            "Invalid Excel worksheet cell style reference.",
        )

    def test_aggregate_worksheet_budgets_mandatory(self):

        for dimension, expected in (
            (
                "A1:GR3000",
                "Excel workbook materialization budget exceeded.",
            ),
            (
                "A1:A60000",
                "Excel workbook row budget exceeded.",
            ),
        ):

            with self.subTest(dimension=dimension):

                entries, types = fixture()

                for part in (SHEET1, SHEET2):

                    entries[part] = self._worksheet_document(
                        f'<dimension ref="{dimension}"/>'
                        '<sheetData/>'
                    )

                self.reject(entries, types, expected)

    def test_worksheet_error_translation(self):

        entries, types = fixture()

        with patch.object(
            guard,
            "validate_client_xlsx_worksheet",
            side_effect=guard.ClientXlsxWorksheetError(
                "Synthetic worksheet rejection."
            ),
        ) as validator:

            self.reject(
                entries,
                types,
                "Synthetic worksheet rejection.",
            )

            validator.assert_called_once()








def _minimal_stylesheet():

    return (
        f'<styleSheet xmlns="{guard.SHEET_NS}">'
        '<numFmts count="1">'
        '<numFmt numFmtId="164" formatCode="yyyy-mm-dd"/>'
        '</numFmts>'
        '<fonts count="1"><font/></fonts>'
        '<fills count="1"><fill><patternFill/></fill></fills>'
        '<borders count="1"><border/></borders>'
        '<cellStyleXfs count="1">'
        '<xf numFmtId="0" fontId="0" fillId="0" borderId="0"/>'
        '</cellStyleXfs>'
        '<cellXfs count="2">'
        '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
        '<xf numFmtId="164" fontId="0" fillId="0" borderId="0" xfId="0"/>'
        '</cellXfs>'
        '<cellStyles count="1">'
        '<cellStyle name="Normal" xfId="0" builtinId="0"/>'
        '</cellStyles>'
        '</styleSheet>'
    ).encode("utf-8")



def _metadata_documents():

    return {
        "docProps/core.xml": (
            '<coreProperties xmlns="http://schemas.openxmlformats.org/'
            'package/2006/metadata/core-properties" '
            'xmlns:dc="http://purl.org/dc/elements/1.1/">'
            '<dc:title>Synthetic metadata title</dc:title>'
            '</coreProperties>'
        ).encode("utf-8"),
        "docProps/app.xml": (
            '<Properties xmlns="http://schemas.openxmlformats.org/'
            'officeDocument/2006/extended-properties">'
            '<Application>Synthetic application</Application>'
            '</Properties>'
        ).encode("utf-8"),
        "docProps/custom.xml": (
            '<Properties xmlns="http://schemas.openxmlformats.org/'
            'officeDocument/2006/custom-properties" '
            'xmlns:vt="http://schemas.openxmlformats.org/'
            'officeDocument/2006/docPropsVTypes">'
            '<property fmtid="{D5CDD505-2E9C-101B-9397-08002B2CF9AE}" '
            'pid="2" name="Synthetic property">'
            '<vt:lpwstr>Synthetic property value</vt:lpwstr>'
            '</property></Properties>'
        ).encode("utf-8"),
        "xl/theme/theme1.xml": (
            '<theme xmlns="http://schemas.openxmlformats.org/'
            'drawingml/2006/main" name="Synthetic theme">'
            '<themeElements/>'
            '</theme>'
        ).encode("utf-8"),
    }


if __name__ == "__main__":
    unittest.main()
