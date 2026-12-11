"""Standalone bounded ZIP archive validation for Client XLSX uploads."""
import io
import stat
import struct
import zipfile
import zlib

CLIENT_XLSX_MAX_BYTES = 10 * 1024 * 1024
CLIENT_XLSX_MAX_MEMBERS = 512
CLIENT_XLSX_MAX_MEMBER_BYTES = 32 * 1024 * 1024
CLIENT_XLSX_MAX_TOTAL_BYTES = 64 * 1024 * 1024
CLIENT_XLSX_READ_CHUNK = 64 * 1024
LOCAL_SIGNATURE = bytes.fromhex("504b0304")
ALLOWED_COMPRESSION = {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED}


class ClientXlsxArchiveError(ValueError):
    """Safe archive validation error."""


def _member_identity(member):
    name = member.orig_filename
    if (
        not name or name.startswith("/") or chr(92) in name
        or ":" in name or name != member.filename
        or any(ord(c) < 32 or ord(c) == 127 for c in name)
    ):
        raise ClientXlsxArchiveError("Unsafe Excel archive member.")

    normalized = name[:-1] if name.endswith("/") else name
    if any(part in {"", ".", ".."} for part in normalized.split("/")):
        raise ClientXlsxArchiveError("Unsafe Excel archive member.")

    if member.create_system == 3:
        kind = stat.S_IFMT((member.external_attr >> 16) & 0xFFFF)
        if kind not in {0, stat.S_IFREG, stat.S_IFDIR}:
            raise ClientXlsxArchiveError("Unsupported Excel archive member.")
        if (
            (kind == stat.S_IFDIR and not member.is_dir())
            or (kind == stat.S_IFREG and member.is_dir())
        ):
            raise ClientXlsxArchiveError("Invalid Excel archive member.")

    if member.is_dir() and member.file_size != 0:
        raise ClientXlsxArchiveError("Invalid Excel archive directory.")

    return normalized.casefold()



def _validate_central_directory(payload):
    """Validate classic ZIP metadata before ZipFile allocates members.

    ZIP64 local headers remain permitted. Archive-level ZIP64
    extensions and split archives are outside the Client policy.
    """
    end_signature = bytes.fromhex("504b0506")
    central_signature = bytes.fromhex("504b0102")

    end_size = 22
    central_size = 46
    max_comment = 65535

    def invalid():
        raise ClientXlsxArchiveError("Invalid Excel archive data.")

    if len(payload) < end_size:
        invalid()

    search_start = max(
        0, len(payload) - end_size - max_comment
    )

    end_offset = payload.rfind(
        end_signature, search_start
    )

    if end_offset < 0:
        invalid()

    if end_offset + end_size > len(payload):
        invalid()

    (
        signature,
        disk_number,
        central_disk,
        disk_members,
        total_members,
        directory_size,
        directory_offset,
        comment_size,
    ) = struct.unpack_from(
        "<4s4H2IH", payload, end_offset
    )

    if signature != end_signature:
        invalid()

    if end_offset + end_size + comment_size != len(payload):
        invalid()

    if disk_number != 0 or central_disk != 0:
        invalid()

    if disk_members != total_members:
        invalid()

    if (
        total_members == 0xFFFF
        or directory_size == 0xFFFFFFFF
        or directory_offset == 0xFFFFFFFF
    ):
        invalid()

    if (
        total_members == 0
        or total_members > CLIENT_XLSX_MAX_MEMBERS
    ):
        raise ClientXlsxArchiveError(
            "Excel archive member count limit exceeded."
        )

    if directory_offset < 30:
        invalid()

    if directory_size < total_members * central_size:
        invalid()

    if directory_offset + directory_size != end_offset:
        invalid()

    cursor = directory_offset
    actual_members = 0
    local_offsets = set()

    while cursor < end_offset:

        actual_members += 1

        if actual_members > CLIENT_XLSX_MAX_MEMBERS:
            raise ClientXlsxArchiveError(
                "Excel archive member count limit exceeded."
            )

        if actual_members > total_members:
            invalid()

        if cursor + central_size > end_offset:
            invalid()

        fields = struct.unpack_from(
            "<4s6H3I5H2I", payload, cursor
        )

        if fields[0] != central_signature:
            invalid()

        compressed_size = fields[8]
        uncompressed_size = fields[9]
        filename_size = fields[10]
        extra_size = fields[11]
        member_comment_size = fields[12]
        member_disk = fields[13]
        local_offset = fields[16]

        if (
            member_disk != 0
            or filename_size == 0
            or compressed_size == 0xFFFFFFFF
            or uncompressed_size == 0xFFFFFFFF
            or local_offset == 0xFFFFFFFF
        ):
            invalid()

        next_cursor = (
            cursor
            + central_size
            + filename_size
            + extra_size
            + member_comment_size
        )

        if next_cursor > end_offset:
            invalid()

        if local_offset in local_offsets:
            invalid()

        if local_offset + 30 > directory_offset:
            invalid()

        if payload[local_offset:local_offset + 4] != LOCAL_SIGNATURE:
            invalid()

        local_offsets.add(local_offset)
        cursor = next_cursor

    if cursor != end_offset or actual_members != total_members:
        invalid()

    if 0 not in local_offsets:
        invalid()

    return directory_offset



def _validate_local_members(payload, members, directory_offset):
    """Validate local record boundaries before opening ZIP members."""

    descriptor_signature = bytes.fromhex("504b0708")

    def invalid():
        raise ClientXlsxArchiveError(
            "Invalid Excel archive data."
        )

    ordered = sorted(
        members, key=lambda member: member.header_offset
    )

    if not ordered or ordered[0].header_offset != 0:
        invalid()

    for index, member in enumerate(ordered):

        offset = member.header_offset

        boundary = (
            ordered[index + 1].header_offset
            if index + 1 < len(ordered)
            else directory_offset
        )

        if (
            offset < 0
            or boundary > directory_offset
            or offset + 30 > boundary
        ):
            invalid()

        (
            signature,
            version,
            flags,
            compression,
            modified_time,
            modified_date,
            local_crc,
            local_compressed,
            local_uncompressed,
            filename_size,
            extra_size,
        ) = struct.unpack_from(
            "<4s5H3I2H", payload, offset
        )

        if signature != LOCAL_SIGNATURE:
            invalid()

        if (
            flags != member.flag_bits
            or compression != member.compress_type
        ):
            invalid()

        if filename_size == 0:
            invalid()

        filename_start = offset + 30
        filename_end = filename_start + filename_size
        extra_end = filename_end + extra_size

        if extra_end > boundary:
            invalid()

        filename_bytes = payload[
            filename_start:filename_end
        ]

        try:
            filename = filename_bytes.decode(
                "utf-8" if flags & 0x800 else "cp437"
            )
        except UnicodeError:
            invalid()

        if filename != member.orig_filename:
            invalid()

        extra = payload[filename_end:extra_end]
        extra_cursor = 0
        zip64_extra = None

        while extra_cursor < len(extra):

            if extra_cursor + 4 > len(extra):
                invalid()

            field_id, field_size = struct.unpack_from(
                "<HH", extra, extra_cursor
            )

            field_start = extra_cursor + 4
            field_end = field_start + field_size

            if field_end > len(extra):
                invalid()

            if field_id == 1:

                if zip64_extra is not None:
                    invalid()

                zip64_extra = extra[
                    field_start:field_end
                ]

            extra_cursor = field_end

        zip64_uncompressed = (
            local_uncompressed == 0xFFFFFFFF
        )

        zip64_compressed = (
            local_compressed == 0xFFFFFFFF
        )

        local_zip64 = (
            zip64_uncompressed or zip64_compressed
        )

        if local_zip64:

            if zip64_extra is None or version < 45:
                invalid()

            required_bytes = 8 * (
                int(zip64_uncompressed)
                + int(zip64_compressed)
            )

            if len(zip64_extra) != required_bytes:
                invalid()

            position = 0

            if zip64_uncompressed:
                local_uncompressed = struct.unpack_from(
                    "<Q", zip64_extra, position
                )[0]
                position += 8

            if zip64_compressed:
                local_compressed = struct.unpack_from(
                    "<Q", zip64_extra, position
                )[0]

        has_descriptor = bool(flags & 8)

        if has_descriptor:

            if local_crc not in (0, member.CRC):
                invalid()

            if local_compressed not in (
                0, member.compress_size
            ):
                invalid()

            if local_uncompressed not in (
                0, member.file_size
            ):
                invalid()

        else:

            if (
                local_crc != member.CRC
                or local_compressed != member.compress_size
                or local_uncompressed != member.file_size
            ):
                invalid()

        data_end = extra_end + member.compress_size

        if data_end > boundary:
            invalid()

        if not has_descriptor:

            if data_end != boundary:
                invalid()

            continue

        descriptor = payload[data_end:boundary]

        descriptor_format = (
            "<IQQ" if local_zip64 else "<III"
        )

        descriptor_size = struct.calcsize(
            descriptor_format
        )

        if len(descriptor) == descriptor_size + 4:

            if descriptor[:4] != descriptor_signature:
                invalid()

            descriptor = descriptor[4:]

        elif len(descriptor) != descriptor_size:
            invalid()

        crc, compressed, uncompressed = struct.unpack(
            descriptor_format, descriptor
        )

        if (
            crc != member.CRC
            or compressed != member.compress_size
            or uncompressed != member.file_size
        ):
            invalid()



def _verify_member_stream(payload, member):
    """Independently verify a structurally validated ZIP member.

    Central-directory size limits and local record boundaries
    must already have been verified by the caller.
    """

    def invalid():
        raise ClientXlsxArchiveError(
            "Invalid Excel archive data."
        )

    filename_size, extra_size = struct.unpack_from(
        "<HH", payload, member.header_offset + 26
    )

    cursor = (
        member.header_offset
        + 30
        + filename_size
        + extra_size
    )

    end = cursor + member.compress_size

    actual = 0
    crc = 0

    def account(data):
        nonlocal actual, crc

        actual += len(data)

        if actual > member.file_size:
            invalid()

        crc = zlib.crc32(data, crc)

    if member.compress_type == zipfile.ZIP_STORED:

        if member.compress_size != member.file_size:
            invalid()

        while cursor < end:

            stop = min(
                cursor + CLIENT_XLSX_READ_CHUNK,
                end,
            )

            account(payload[cursor:stop])

            cursor = stop

    elif member.compress_type == zipfile.ZIP_DEFLATED:

        decoder = zlib.decompressobj(-15)
        pending = b""

        while True:

            if not pending and cursor < end:

                stop = min(
                    cursor + CLIENT_XLSX_READ_CHUNK,
                    end,
                )

                pending = payload[cursor:stop]
                cursor = stop

            input_size = len(pending)

            # Permit one additional byte only to detect
            # understated uncompressed size declarations.
            allowance = min(
                CLIENT_XLSX_READ_CHUNK,
                member.file_size - actual + 1,
            )

            output = decoder.decompress(
                pending, allowance
            )

            pending = decoder.unconsumed_tail

            account(output)

            if decoder.eof:

                if (
                    decoder.unused_data
                    or pending
                    or cursor != end
                ):
                    invalid()

                break

            # Reject incomplete or non-progressing streams.
            # No unbounded decompressor flush is performed.
            if (
                not output
                and len(pending) == input_size
            ):
                invalid()

    else:
        invalid()

    if (
        actual != member.file_size
        or crc != member.CRC
    ):
        invalid()


def validate_client_xlsx_archive(payload):
    """Validate bounded archive readability without extraction or XML parsing."""
    if not isinstance(payload, bytes):
        raise ClientXlsxArchiveError("Invalid Excel archive data.")
    if not payload or len(payload) > CLIENT_XLSX_MAX_BYTES:
        raise ClientXlsxArchiveError("Excel upload size limit exceeded.")
    if not payload.startswith(LOCAL_SIGNATURE):
        raise ClientXlsxArchiveError("Unsupported Excel archive signature.")

    directory_offset = _validate_central_directory(payload)

    try:
        with zipfile.ZipFile(io.BytesIO(payload), "r") as archive:
            members = archive.infolist()
            if archive.start_dir != directory_offset:
                raise ClientXlsxArchiveError("Invalid Excel archive data.")
            if not members or len(members) > CLIENT_XLSX_MAX_MEMBERS:
                raise ClientXlsxArchiveError("Excel archive member count limit exceeded.")

            names = set()
            declared_total = 0
            actual_total = 0

            for member in members:
                identity = _member_identity(member)
                if identity in names:
                    raise ClientXlsxArchiveError("Duplicate Excel archive member.")
                names.add(identity)

                if member.flag_bits & 0x2041:
                    raise ClientXlsxArchiveError("Encrypted Excel archive member.")
                if member.compress_type not in ALLOWED_COMPRESSION:
                    raise ClientXlsxArchiveError("Unsupported Excel archive compression.")
                if (
                    member.file_size < 0 or member.compress_size < 0
                    or member.file_size > CLIENT_XLSX_MAX_MEMBER_BYTES
                ):
                    raise ClientXlsxArchiveError("Excel archive member size limit exceeded.")

                declared_total += member.file_size
                if declared_total > CLIENT_XLSX_MAX_TOTAL_BYTES:
                    raise ClientXlsxArchiveError("Excel archive total size limit exceeded.")

            _validate_local_members(
                payload, members, directory_offset
            )

            for member in members:
                _verify_member_stream(payload, member)

            for member in members:
                actual_member = 0
                with archive.open(member, "r") as stream:
                    while True:
                        chunk = stream.read(CLIENT_XLSX_READ_CHUNK)
                        if not chunk:
                            break
                        actual_member += len(chunk)
                        actual_total += len(chunk)
                        if actual_member > CLIENT_XLSX_MAX_MEMBER_BYTES:
                            raise ClientXlsxArchiveError("Excel archive member size limit exceeded.")
                        if actual_total > CLIENT_XLSX_MAX_TOTAL_BYTES:
                            raise ClientXlsxArchiveError("Excel archive total size limit exceeded.")

                if actual_member != member.file_size:
                    raise ClientXlsxArchiveError("Inconsistent Excel archive data.")

            if actual_total != declared_total:
                raise ClientXlsxArchiveError("Inconsistent Excel archive data.")

    except ClientXlsxArchiveError:
        raise
    except (
        zipfile.BadZipFile, zipfile.LargeZipFile, OSError,
        EOFError, RuntimeError, NotImplementedError, ValueError,
        struct.error, zlib.error,
    ):
        raise ClientXlsxArchiveError("Invalid Excel archive data.") from None
