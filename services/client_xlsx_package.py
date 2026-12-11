"""Standalone package-wide XML preflight for Client XLSX uploads."""

import io
import struct
import zipfile
import zlib

from .client_xlsx_archive import (
    ClientXlsxArchiveError,
    validate_client_xlsx_archive,
)

from .client_xlsx_xml import (
    ClientXlsxXmlError,
    validate_client_xml_document,
)


from .client_xlsx_manifest import (
    CLIENT_MANIFEST_MAX_BYTES,
    MANIFEST_NAME,
    ClientXlsxManifestError,
    validate_client_xlsx_manifest,
)


CLIENT_PACKAGE_MAX_XML_ELEMENTS = 3_000_000
CLIENT_PACKAGE_MAX_XML_CHARACTERS = 16_777_216


class ClientXlsxPackageError(ValueError):
    """Safe workbook package validation error."""


def _validate_client_xlsx_xml_package(
    payload, *, semantic_manifest=False
):
    """Validate the archive and every non-directory package member.

    This intentionally conservative XML-only policy does not trust
    member filename extensions when determining validation coverage.

    Relationship semantics, workbook structure and worksheet-specific
    resource limits must be verified separately before workbook loading.
    """

    try:

        validate_client_xlsx_archive(payload)

    except ClientXlsxArchiveError as exc:

        raise ClientXlsxPackageError(str(exc)) from None

    totals = {
        "documents": 0,
        "bytes": 0,
        "elements": 0,
        "attributes": 0,
        "namespaces": 0,
        "characters": 0,
        "max_depth": 0,
    }

    try:

        with zipfile.ZipFile(io.BytesIO(payload), "r") as archive:

            members = [
                member
                for member in archive.infolist()
                if not member.is_dir()
            ]

            names = {
                member.filename
                for member in members
            }

            if "[Content_Types].xml" not in names:
                raise ClientXlsxPackageError(
                    "Excel package content-types manifest missing."
                )


            if semantic_manifest:

                manifest_info = archive.getinfo(MANIFEST_NAME)

                if manifest_info.file_size > CLIENT_MANIFEST_MAX_BYTES:
                    raise ClientXlsxPackageError(
                        "Excel manifest size limit exceeded."
                    )

            for member in members:

                with archive.open(member, "r") as stream:

                    stats = validate_client_xml_document(
                        stream,
                        remaining_elements=(
                            CLIENT_PACKAGE_MAX_XML_ELEMENTS
                            - totals["elements"]
                        ),
                        remaining_characters=(
                            CLIENT_PACKAGE_MAX_XML_CHARACTERS
                            - totals["characters"]
                        ),
                    )

                if stats["bytes"] != member.file_size:
                    raise ClientXlsxPackageError(
                        "Inconsistent Excel package data."
                    )

                totals["documents"] += 1

                for key in (
                    "bytes",
                    "elements",
                    "attributes",
                    "namespaces",
                    "characters",
                ):
                    totals[key] += stats[key]

                totals["max_depth"] = max(
                    totals["max_depth"],
                    stats["max_depth"],
                )

                if (
                    totals["elements"]
                    > CLIENT_PACKAGE_MAX_XML_ELEMENTS
                ):
                    raise ClientXlsxPackageError(
                        "Excel package XML element budget exceeded."
                    )

                if (
                    totals["characters"]
                    > CLIENT_PACKAGE_MAX_XML_CHARACTERS
                ):
                    raise ClientXlsxPackageError(
                        "Excel package XML character budget exceeded."
                    )


            if semantic_manifest:

                with archive.open(
                    manifest_info, "r"
                ) as manifest_stream:

                    manifest_payload = manifest_stream.read(
                        CLIENT_MANIFEST_MAX_BYTES + 1
                    )

                if len(manifest_payload) > CLIENT_MANIFEST_MAX_BYTES:
                    raise ClientXlsxPackageError(
                        "Excel manifest size limit exceeded."
                    )

                if len(manifest_payload) != manifest_info.file_size:
                    raise ClientXlsxPackageError(
                        "Inconsistent Excel package data."
                    )

                totals["manifest"] = validate_client_xlsx_manifest(
                    manifest_payload,
                    names,
                )

    except ClientXlsxPackageError:
        raise

    except ClientXlsxXmlError as exc:
        raise ClientXlsxPackageError(str(exc)) from None

    except ClientXlsxManifestError as exc:
        raise ClientXlsxPackageError(str(exc)) from None

    except (
        zipfile.BadZipFile,
        OSError,
        EOFError,
        RuntimeError,
        NotImplementedError,
        ValueError,
        struct.error,
        zlib.error,
    ):
        raise ClientXlsxPackageError(
            "Invalid Excel package data."
        ) from None

    return totals


def validate_client_xlsx_package(payload):
    """Require archive, XML and semantic manifest validation.

    This entry point is mandatory for subsequent protected Client
    workbook validation. Relationship and worksheet resource checks
    must still be completed before OpenPyXL workbook loading.
    """

    return _validate_client_xlsx_xml_package(
        payload,
        semantic_manifest=True,
    )
