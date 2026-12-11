"""Standalone bounded XML validation for protected Client XLSX uploads."""

import pyexpat


CLIENT_XML_MAX_BYTES = 32 * 1024 * 1024
CLIENT_XML_READ_CHUNK = 64 * 1024
CLIENT_XML_MAX_DEPTH = 64
CLIENT_XML_MAX_ELEMENTS = 3_000_000
CLIENT_XML_MAX_ATTRIBUTES = 64
CLIENT_XML_MAX_ATTRIBUTE_CHARS = 65_536
CLIENT_XML_MAX_ELEMENT_TEXT = 1_048_576
CLIENT_XML_MAX_TOTAL_CHARS = 16_777_216
CLIENT_XML_MAX_NAME_CHARS = 1024


class ClientXlsxXmlError(ValueError):
    """Safe validation error without uploaded document contents."""


def validate_client_xml_document(
    stream,
    *,
    remaining_elements=None,
    remaining_characters=None,
):
    """Validate one binary XML stream without constructing a document tree.

    This standalone function does not select archive parts, load
    workbooks, resolve relationships or perform application operations.
    """


    for allowance in (
        remaining_elements,
        remaining_characters,
    ):

        if allowance is not None and (
            type(allowance) is not int
            or allowance < 0
        ):
            raise ClientXlsxXmlError(
                "Invalid Excel XML budget."
            )

    parser = pyexpat.ParserCreate(namespace_separator=" ")

    if not (
        hasattr(parser, "SetReparseDeferralEnabled")
        and hasattr(parser, "GetReparseDeferralEnabled")
    ):
        raise ClientXlsxXmlError(
            "Required XML parser protection unavailable."
        )

    parser.SetReparseDeferralEnabled(True)

    if not parser.GetReparseDeferralEnabled():
        raise ClientXlsxXmlError(
            "Required XML parser protection unavailable."
        )

    if not parser.SetParamEntityParsing(
        pyexpat.XML_PARAM_ENTITY_PARSING_NEVER
    ):
        raise ClientXlsxXmlError(
            "Required XML parser protection unavailable."
        )

    parser.buffer_text = False

    bytes_read = 0
    elements = 0
    attributes_seen = 0
    namespaces_seen = 0
    characters = 0
    max_depth = 0

    pending_namespaces = 0
    pending_namespace_chars = 0

    element_text = []

    def fail(message):
        raise ClientXlsxXmlError(message)

    def account_characters(count):
        nonlocal characters

        characters += count

        if characters > CLIENT_XML_MAX_TOTAL_CHARS:
            fail("Excel XML character budget exceeded.")

        if (
            remaining_characters is not None
            and characters > remaining_characters
        ):
            fail("Excel package XML character budget exceeded.")

    def reject_doctype(*args):
        fail("Excel XML document type prohibited.")

    def reject_entity(*args):
        fail("Excel XML entity declaration prohibited.")

    def reject_external_entity(*args):
        fail("Excel XML external entity prohibited.")

    def reject_processing_instruction(*args):
        fail("Excel XML processing instruction prohibited.")

    def xml_declaration(version, encoding, standalone):

        if version != "1.0":
            fail("Unsupported Excel XML declaration.")

        if encoding is not None:

            allowed = {
                "UTF-8",
                "UTF-16",
                "UTF-16LE",
                "UTF-16BE",
            }

            if encoding.upper() not in allowed:
                fail("Unsupported Excel XML encoding.")

    def start_namespace(prefix, uri):

        nonlocal pending_namespaces
        nonlocal pending_namespace_chars
        nonlocal namespaces_seen

        pending_namespaces += 1
        namespaces_seen += 1

        if pending_namespaces > CLIENT_XML_MAX_ATTRIBUTES:
            fail("Excel XML attribute limit exceeded.")

        length = len(prefix or "") + len(uri or "")

        pending_namespace_chars += length

        if (
            pending_namespace_chars
            > CLIENT_XML_MAX_ATTRIBUTE_CHARS
        ):
            fail("Excel XML attribute character limit exceeded.")

        account_characters(length)

    def start_element(name, attributes):

        nonlocal elements
        nonlocal attributes_seen
        nonlocal max_depth
        nonlocal pending_namespaces
        nonlocal pending_namespace_chars

        if len(name) > CLIENT_XML_MAX_NAME_CHARS:
            fail("Excel XML name limit exceeded.")

        depth = len(element_text) + 1

        if depth > CLIENT_XML_MAX_DEPTH:
            fail("Excel XML depth limit exceeded.")

        elements += 1

        if elements > CLIENT_XML_MAX_ELEMENTS:
            fail("Excel XML element limit exceeded.")

        if (
            remaining_elements is not None
            and elements > remaining_elements
        ):
            fail("Excel package XML element budget exceeded.")

        if (
            len(attributes) + pending_namespaces
            > CLIENT_XML_MAX_ATTRIBUTES
        ):
            fail("Excel XML attribute limit exceeded.")

        attribute_chars = 0

        for key, value in attributes.items():

            if len(key) > CLIENT_XML_MAX_NAME_CHARS:
                fail("Excel XML name limit exceeded.")

            attribute_chars += len(key) + len(value)

            if (
                attribute_chars + pending_namespace_chars
                > CLIENT_XML_MAX_ATTRIBUTE_CHARS
            ):
                fail("Excel XML attribute character limit exceeded.")

        account_characters(attribute_chars)

        attributes_seen += len(attributes)

        pending_namespaces = 0
        pending_namespace_chars = 0

        element_text.append(0)

        max_depth = max(max_depth, depth)

    def end_element(name):

        if not element_text:
            fail("Invalid Excel XML document.")

        element_text.pop()

    def character_data(data):

        length = len(data)

        account_characters(length)

        if element_text:

            element_text[-1] += length

            if (
                element_text[-1]
                > CLIENT_XML_MAX_ELEMENT_TEXT
            ):
                fail("Excel XML element text limit exceeded.")

    parser.StartDoctypeDeclHandler = reject_doctype
    parser.EntityDeclHandler = reject_entity
    parser.UnparsedEntityDeclHandler = reject_entity
    parser.ExternalEntityRefHandler = reject_external_entity
    parser.ProcessingInstructionHandler = reject_processing_instruction

    parser.XmlDeclHandler = xml_declaration
    parser.StartNamespaceDeclHandler = start_namespace
    parser.StartElementHandler = start_element
    parser.EndElementHandler = end_element
    parser.CharacterDataHandler = character_data

    try:

        while True:

            requested = min(
                CLIENT_XML_READ_CHUNK,
                CLIENT_XML_MAX_BYTES - bytes_read + 1,
            )

            chunk = stream.read(requested)

            if not isinstance(chunk, bytes):
                fail("Invalid Excel XML document.")

            if len(chunk) > requested:
                fail("Invalid Excel XML stream.")

            if not chunk:
                break

            bytes_read += len(chunk)

            if bytes_read > CLIENT_XML_MAX_BYTES:
                fail("Excel XML document size limit exceeded.")

            parser.Parse(chunk, False)

        parser.Parse(b"", True)

    except ClientXlsxXmlError:
        raise

    except (
        pyexpat.ExpatError,
        UnicodeError,
        LookupError,
        OSError,
        EOFError,
        ValueError,
        TypeError,
    ):
        raise ClientXlsxXmlError(
            "Invalid Excel XML document."
        ) from None

    if elements == 0 or element_text:
        fail("Invalid Excel XML document.")

    return {
        "bytes": bytes_read,
        "elements": elements,
        "attributes": attributes_seen,
        "namespaces": namespaces_seen,
        "characters": characters,
        "max_depth": max_depth,
    }
