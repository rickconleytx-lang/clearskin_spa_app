
"""Regression coverage for standard Excel compatibility."""

import io
import unittest
import zipfile

from xml.etree import ElementTree

from openpyxl import Workbook
from openpyxl.styles import Font

from services.client_xlsx_runtime import (
    ClientXlsxReaderError,
    read_client_xlsx_rows_isolated,
)


WORKBOOK_TYPE = (
    "application/vnd.openxmlformats-officedocument."
    "spreadsheetml.sheet.main+xml"
)

MC = (
    "http://schemas.openxmlformats.org/"
    "markup-compatibility/2006"
)

XR = (
    "http://schemas.microsoft.com/"
    "office/spreadsheetml/2014/revision"
)

XR2 = (
    "http://schemas.microsoft.com/"
    "office/spreadsheetml/2015/revision2"
)

X14 = (
    "http://schemas.microsoft.com/"
    "office/spreadsheetml/2009/9/main"
)

X15 = (
    "http://schemas.microsoft.com/"
    "office/spreadsheetml/2010/11/main"
)

X15AC = (
    "http://schemas.microsoft.com/"
    "office/spreadsheetml/2010/11/ac"
)

SLICER_URI = "{EB79DEF2-80B8-43E5-95BD-54CBDDF9020C}"

TIMELINE_URI = "{9260A510-F301-46A8-8635-F512D64BE5F5}"

ROWS = [
    ["First Name", "Last Name", "Email",
     "allergies", "medication"],
    ["Synthetic", "Excel01",
     "excel01@example.invalid",
     "Shellfish, soy", "Vitamin D"],
    ["Synthetic", "Excel02",
     "excel02@example.invalid",
     "Dogs\nPollen", "Vitamin B12\nMoisturizer"],
    ["Synthetic", "Excel03",
     "excel03@example.invalid", "", ""],
]


def replace_once(text, old, new):
    if text.count(old) != 1:
        raise AssertionError(
            "Unexpected synthetic XML fixture structure."
        )

    return text.replace(old, new, 1)


def manifest_annotation(payload):
    root = ElementTree.fromstring(payload)

    defaults = [
        child for child in root
        if child.tag.endswith("}Default")
        and child.get("Extension") == "xml"
    ]

    overrides = [
        child for child in root
        if child.tag.endswith("}Override")
        and child.get("PartName") == "/xl/workbook.xml"
    ]

    if len(defaults) != 1 or len(overrides) != 1:
        raise AssertionError("Unexpected manifest fixture.")

    defaults[0].set("ContentType", WORKBOOK_TYPE)
    root.remove(overrides[0])

    return ElementTree.tostring(
        root, encoding="utf-8"
    )


def workbook_annotations(payload):
    text = payload.decode("utf-8")

    annotations = (
        f'<mc:AlternateContent xmlns:mc="{MC}">'
        f'<mc:Choice Requires="x15" xmlns:x15="{X15}">'
        f'<x15ac:absPath xmlns:x15ac="{X15AC}" '
        'url="C:/Synthetic/"/>'
        '</mc:Choice>'
        '</mc:AlternateContent>'
        f'<xr:revisionPtr xmlns:xr="{XR}" '
        'revIDLastSave="0" documentId="Synthetic"/>'
    )

    text = replace_once(
        text,
        "<bookViews>",
        annotations + "<bookViews>"
    )

    text = replace_once(
        text,
        "<workbookView ",
        f'<workbookView xmlns:xr2="{XR2}" '
        'xr2:uid="{00000000-0000-0000-0000-000000000001}" '
    )

    return text.encode("utf-8")


def stylesheet_annotations(
    payload, unknown_extension=False,
    unknown_attribute=False
):
    text = payload.decode("utf-8")

    attributes = (
        f'xmlns:mc="{MC}" '
        f'xmlns:x14="{X14}" '
        f'xmlns:x15="{X15}" '
        'mc:Ignorable="x14 x15" '
    )

    if unknown_attribute:
        attributes += 'mc:MustUnderstand="x14" '

    text = replace_once(
        text,
        "<styleSheet ",
        "<styleSheet " + attributes
    )

    uri = (
        "{00000000-0000-0000-0000-000000000099}"
        if unknown_extension else SLICER_URI
    )

    extensions = (
        '<extLst>'
        f'<ext uri="{uri}">'
        '<x14:slicerStyles '
        'defaultSlicerStyle="SlicerStyleLight1"/>'
        '</ext>'
        f'<ext uri="{TIMELINE_URI}">'
        '<x15:timelineStyles '
        'defaultTimelineStyle="TimeSlicerStyleLight1"/>'
        '</ext>'
        '</extLst>'
    )

    text = replace_once(
        text,
        "</styleSheet>",
        extensions + "</styleSheet>"
    )

    return text.encode("utf-8")


def make_workbook(
    manifest=False,
    workbook=False,
    stylesheet=False,
    unknown_extension=False,
    unknown_attribute=False
):
    original = io.BytesIO()

    book = Workbook()

    try:
        sheet = book.active

        for row in ROWS:
            sheet.append(row)

        sheet["A1"].font = Font(bold=True)

        book.save(original)

    finally:
        book.close()

    result = io.BytesIO()

    with zipfile.ZipFile(original, "r") as incoming:
        with zipfile.ZipFile(
            result,
            "w",
            compression=zipfile.ZIP_DEFLATED
        ) as outgoing:

            for name in incoming.namelist():
                payload = incoming.read(name)

                if (
                    manifest
                    and name == "[Content_Types].xml"
                ):
                    payload = manifest_annotation(payload)

                if workbook and name == "xl/workbook.xml":
                    payload = workbook_annotations(payload)

                if stylesheet and name == "xl/styles.xml":
                    payload = stylesheet_annotations(
                        payload,
                        unknown_extension=unknown_extension,
                        unknown_attribute=unknown_attribute,
                    )

                outgoing.writestr(name, payload)

    return result.getvalue()


class ExcelOfficeCompatibilityTests(unittest.TestCase):

    def assert_records_preserved(self, **options):
        payload = make_workbook(**options)

        rows = read_client_xlsx_rows_isolated(payload)

        def normalize(records):
            result = []

            for row in records:
                values = [
                    "" if value is None else value
                    for value in row
                ]

                while values and values[-1] == "":
                    values.pop()

                result.append(values)

            return result

        self.assertEqual(len(rows), 4)

        self.assertEqual(
            normalize(rows),
            normalize(ROWS)
        )

    def test_standard_workbook(self):
        self.assert_records_preserved()

    def test_workbook_default_content_type(self):
        self.assert_records_preserved(manifest=True)

    def test_office_workbook_annotations(self):
        self.assert_records_preserved(workbook=True)

    def test_office_stylesheet_annotations(self):
        self.assert_records_preserved(stylesheet=True)

    def test_combined_office_compatibility(self):
        self.assert_records_preserved(
            manifest=True,
            workbook=True,
            stylesheet=True
        )

    def test_unknown_stylesheet_extension_rejected(self):
        payload = make_workbook(
            stylesheet=True,
            unknown_extension=True
        )

        with self.assertRaises(ClientXlsxReaderError):
            read_client_xlsx_rows_isolated(payload)

    def test_unknown_stylesheet_attribute_rejected(self):
        payload = make_workbook(
            stylesheet=True,
            unknown_attribute=True
        )

        with self.assertRaises(ClientXlsxReaderError):
            read_client_xlsx_rows_isolated(payload)


if __name__ == "__main__":
    unittest.main()
