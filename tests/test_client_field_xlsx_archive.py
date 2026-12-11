"""Permanent standalone Client XLSX archive regression tests."""
import importlib.util
import io
import stat
import struct
import unittest
import warnings
import zipfile
from pathlib import Path
from unittest.mock import patch

path = Path(__file__).resolve().parents[1] / "services" / "client_xlsx_archive.py"
spec = importlib.util.spec_from_file_location("_client_archive_test", path)
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)

CENTRAL_SIGNATURE = bytes.fromhex("504b0102")


def make_archive(entries, compression=zipfile.ZIP_STORED):
    buffer = io.BytesIO()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        with zipfile.ZipFile(buffer, "w", compression=compression) as archive:
            for name, value in entries:
                archive.writestr(name, value)
    return buffer.getvalue()


class ClientXlsxArchiveTests(unittest.TestCase):
    def reject(self, payload, reason):
        with self.assertRaises(guard.ClientXlsxArchiveError) as result:
            guard.validate_client_xlsx_archive(payload)
        self.assertEqual(str(result.exception), reason)

    def test_valid_stored_and_deflated_archives(self):
        for compression in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            with self.subTest(compression=compression):
                payload = make_archive([
                    ("[Content_Types].xml", b"<Types/>"),
                    ("xl/workbook.xml", b"<workbook/>"),
                    ("xl/worksheets/sheet1.xml", b"<worksheet/>"),
                ], compression)
                self.assertEqual(payload[:4], bytes([80, 75, 3, 4]))
                self.assertIsNone(guard.validate_client_xlsx_archive(payload))

    def test_invalid_and_empty_archives(self):
        self.reject(b"", "Excel upload size limit exceeded.")
        self.reject(b"Not ZIP", "Unsupported Excel archive signature.")
        self.reject(make_archive([]), "Unsupported Excel archive signature.")
        self.reject(make_archive([("a.xml", b"a")])[:-10],
                    "Invalid Excel archive data.")

    def test_upload_byte_limit(self):
        payload = make_archive([("a.xml", b"data")])
        with patch.object(guard, "CLIENT_XLSX_MAX_BYTES", len(payload)):
            guard.validate_client_xlsx_archive(payload)
        with patch.object(guard, "CLIENT_XLSX_MAX_BYTES", len(payload) - 1):
            self.reject(payload, "Excel upload size limit exceeded.")

    def test_archive_member_limit(self):
        payload = make_archive([("a.xml", b"a"), ("b.xml", b"b")])
        with patch.object(guard, "CLIENT_XLSX_MAX_MEMBERS", 2):
            guard.validate_client_xlsx_archive(payload)
        with patch.object(guard, "CLIENT_XLSX_MAX_MEMBERS", 1):
            self.reject(payload, "Excel archive member count limit exceeded.")

    def test_individual_member_size_limit(self):
        payload = make_archive([("a.xml", b"a" * 128)], zipfile.ZIP_DEFLATED)
        with patch.object(guard, "CLIENT_XLSX_MAX_MEMBER_BYTES", 128):
            guard.validate_client_xlsx_archive(payload)
        with patch.object(guard, "CLIENT_XLSX_MAX_MEMBER_BYTES", 127):
            self.reject(payload, "Excel archive member size limit exceeded.")

    def test_total_decompressed_size_limit(self):
        payload = make_archive([
            ("a.xml", b"a" * 64), ("b.xml", b"b" * 64)
        ], zipfile.ZIP_DEFLATED)
        with patch.object(guard, "CLIENT_XLSX_MAX_TOTAL_BYTES", 128):
            guard.validate_client_xlsx_archive(payload)
        with patch.object(guard, "CLIENT_XLSX_MAX_TOTAL_BYTES", 127):
            self.reject(payload, "Excel archive total size limit exceeded.")

    def test_unsafe_member_paths(self):
        for name in (
            "../a.xml", "/a.xml", "xl/../a.xml", "xl/./a.xml",
            "xl//a.xml", "xl" + chr(92) + "a.xml", "C:/a.xml",
            "xl/a" + chr(10) + ".xml",
        ):
            with self.subTest(name=name):
                self.reject(make_archive([(name, b"a")]),
                            "Unsafe Excel archive member.")

    def test_duplicate_member_names(self):
        for name in ("xl/a.xml", "XL/A.XML"):
            with self.subTest(name=name):
                self.reject(make_archive([("xl/a.xml", b"a"), (name, b"b")]),
                            "Duplicate Excel archive member.")

    def test_unsupported_compression_rejected(self):
        payload = bytearray(make_archive([("a.xml", b"data")]))
        offset = payload.index(CENTRAL_SIGNATURE)
        struct.pack_into("<H", payload, offset + 10, 99)
        self.reject(bytes(payload), "Unsupported Excel archive compression.")

    def test_encrypted_members_rejected(self):
        payload = bytearray(make_archive([("a.xml", b"data")]))
        offset = payload.index(CENTRAL_SIGNATURE)
        struct.pack_into("<H", payload, offset + 8, 1)
        self.reject(bytes(payload), "Encrypted Excel archive member.")

    def test_crc_corruption_rejected(self):
        marker = b"SYNTHETIC_CRC_TEST"
        payload = bytearray(make_archive([("a.xml", marker)]))
        guard.validate_client_xlsx_archive(bytes(payload))
        payload[payload.index(marker)] ^= 1
        self.reject(bytes(payload), "Invalid Excel archive data.")

    def test_directory_and_symbolic_link_validation(self):
        guard.validate_client_xlsx_archive(make_archive([
            ("xl/", b""), ("xl/a.xml", b"data")
        ]))
        self.reject(make_archive([("xl/", b"data")]),
                    "Invalid Excel archive directory.")
        link = zipfile.ZipInfo("xl/link.xml")
        link.create_system = 3
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        self.reject(make_archive([(link, b"target")]),
                    "Unsupported Excel archive member.")

    def test_bounded_chunk_reads_and_safe_errors(self):
        payload = make_archive([("a.xml", b"a" * 1024)], zipfile.ZIP_DEFLATED)
        sizes = []
        original_read = zipfile.ZipExtFile.read

        def checked_read(stream, size=-1):
            sizes.append(size)
            return original_read(stream, size)

        with patch.object(guard, "CLIENT_XLSX_READ_CHUNK", 17):
            with patch.object(zipfile.ZipExtFile, "read", checked_read):
                guard.validate_client_xlsx_archive(payload)
        self.assertGreater(len(sizes), 1)
        self.assertTrue(all(size == 17 for size in sizes))
        self.reject(make_archive([("../SYNTHETIC_PRIVATE_NAME.xml", b"a")]),
                    "Unsafe Excel archive member.")



    def test_central_directory_archive_comment(self):
        buffer = io.BytesIO()

        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("a.xml", b"data")
            archive.comment = b"Synthetic archive comment"

        guard.validate_client_xlsx_archive(buffer.getvalue())

    def test_central_directory_descriptor_and_local_zip64(self):

        class NonSeekableBuffer(io.BytesIO):

            def seekable(self):
                return False

            def seek(self, *args):
                raise io.UnsupportedOperation("Synthetic stream")

        for descriptor, local_zip64 in (
            (True, False),
            (False, True),
            (True, True),
        ):
            with self.subTest(
                descriptor=descriptor,
                local_zip64=local_zip64,
            ):

                buffer = (
                    NonSeekableBuffer()
                    if descriptor
                    else io.BytesIO()
                )

                with zipfile.ZipFile(
                    buffer, "w",
                    compression=zipfile.ZIP_DEFLATED,
                    allowZip64=True,
                ) as archive:

                    with archive.open(
                        "a.xml", "w",
                        force_zip64=local_zip64,
                    ) as member:
                        member.write(b"Synthetic workbook data")

                guard.validate_client_xlsx_archive(
                    buffer.getvalue()
                )

    def test_central_directory_count_mismatch(self):
        original = make_archive([
            ("a.xml", b"a"),
            ("b.xml", b"b"),
        ])

        for count in (1, 3):

            with self.subTest(count=count):

                payload = bytearray(original)

                end = payload.rfind(
                    bytes.fromhex("504b0506")
                )

                struct.pack_into(
                    "<HH", payload, end + 8,
                    count, count
                )

                self.reject(
                    bytes(payload),
                    "Invalid Excel archive data."
                )

    def test_central_directory_limit_before_zip_allocation(self):
        payload = make_archive([
            ("a.xml", b"a"),
            ("b.xml", b"b"),
        ])

        with patch.object(
            guard, "CLIENT_XLSX_MAX_MEMBERS", 1
        ):
            with patch.object(
                guard.zipfile, "ZipFile"
            ) as reader:

                self.reject(
                    payload,
                    "Excel archive member count limit exceeded."
                )

                reader.assert_not_called()

    def test_central_directory_invalid_boundaries(self):
        original = make_archive([("a.xml", b"data")])

        end = original.rfind(
            bytes.fromhex("504b0506")
        )

        central = original.index(CENTRAL_SIGNATURE)

        cases = (
            (end + 4, "<H", 1),
            (end + 10, "<H", 0xFFFF),
            (end + 12, "<I", 0xFFFFFFFF),
            (end + 16, "<I", 0),
            (end + 20, "<H", 1),
            (central + 28, "<H", 0),
            (central + 28, "<H", 65535),
            (central + 42, "<I", central),
        )

        for offset, fmt, value in cases:

            with self.subTest(
                offset=offset, value=value
            ):

                payload = bytearray(original)

                struct.pack_into(
                    fmt, payload, offset, value
                )

                self.reject(
                    bytes(payload),
                    "Invalid Excel archive data."
                )

        self.reject(
            original + b"Unexpected trailing data",
            "Invalid Excel archive data."
        )

    def test_central_directory_duplicate_local_offsets(self):
        payload = bytearray(make_archive([
            ("a.xml", b"a"),
            ("b.xml", b"b"),
        ]))

        first = payload.index(CENTRAL_SIGNATURE)

        second = payload.index(
            CENTRAL_SIGNATURE, first + 46
        )

        struct.pack_into(
            "<I", payload, second + 42, 0
        )

        self.reject(
            bytes(payload),
            "Invalid Excel archive data."
        )


    def test_local_header_metadata_mismatch(self):

        original = make_archive([("a.xml", b"data")])

        cases = (
            (6, "<H", 8),
            (8, "<H", 8),
            (14, "<I", 0),
            (18, "<I", 3),
            (22, "<I", 5),
        )

        for offset, fmt, value in cases:

            with self.subTest(offset=offset):

                payload = bytearray(original)

                struct.pack_into(
                    fmt, payload, offset, value
                )

                self.reject(
                    bytes(payload),
                    "Invalid Excel archive data."
                )

    def test_local_header_filename_and_extra_boundaries(self):

        original = make_archive([("a.xml", b"data")])

        payload = bytearray(original)
        payload[30] = ord("b")

        self.reject(
            bytes(payload),
            "Invalid Excel archive data."
        )

        for offset in (26, 28):

            with self.subTest(offset=offset):

                payload = bytearray(original)

                struct.pack_into(
                    "<H", payload, offset, 65535
                )

                self.reject(
                    bytes(payload),
                    "Invalid Excel archive data."
                )

    def test_local_header_zip64_metadata(self):

        buffer = io.BytesIO()

        with zipfile.ZipFile(
            buffer, "w",
            compression=zipfile.ZIP_DEFLATED,
            allowZip64=True,
        ) as archive:

            with archive.open(
                "a.xml", "w", force_zip64=True
            ) as member:
                member.write(b"Synthetic workbook data")

        original = buffer.getvalue()

        guard.validate_client_xlsx_archive(original)

        filename_size = struct.unpack_from(
            "<H", original, 26
        )[0]

        extra_start = 30 + filename_size

        payload = bytearray(original)

        struct.pack_into(
            "<Q", payload, extra_start + 4, 1
        )

        self.reject(
            bytes(payload),
            "Invalid Excel archive data."
        )

        payload = bytearray(original)

        struct.pack_into(
            "<H", payload, extra_start + 2, 65535
        )

        self.reject(
            bytes(payload),
            "Invalid Excel archive data."
        )

    def test_local_data_descriptor_metadata(self):

        class NonSeekableBuffer(io.BytesIO):

            def seekable(self):
                return False

            def seek(self, *args):
                raise io.UnsupportedOperation(
                    "Synthetic stream"
                )

        for local_zip64 in (False, True):

            with self.subTest(local_zip64=local_zip64):

                buffer = NonSeekableBuffer()

                with zipfile.ZipFile(
                    buffer, "w",
                    compression=zipfile.ZIP_DEFLATED,
                    allowZip64=True,
                ) as archive:

                    with archive.open(
                        "a.xml", "w",
                        force_zip64=local_zip64,
                    ) as member:
                        member.write(b"Synthetic descriptor data")

                original = buffer.getvalue()

                guard.validate_client_xlsx_archive(original)

                central = original.index(
                    CENTRAL_SIGNATURE
                )

                descriptor_size = (
                    24 if local_zip64 else 16
                )

                descriptor = central - descriptor_size

                self.assertEqual(
                    original[descriptor:descriptor + 4],
                    bytes.fromhex("504b0708"),
                )

                for relative_offset in (0, 4, 8):

                    payload = bytearray(original)
                    payload[descriptor + relative_offset] ^= 1

                    self.reject(
                        bytes(payload),
                        "Invalid Excel archive data."
                    )

    def test_local_data_descriptor_without_signature(self):

        class NonSeekableBuffer(io.BytesIO):

            def seekable(self):
                return False

            def seek(self, *args):
                raise io.UnsupportedOperation(
                    "Synthetic stream"
                )

        buffer = NonSeekableBuffer()

        with zipfile.ZipFile(
            buffer, "w",
            compression=zipfile.ZIP_DEFLATED,
        ) as archive:
            archive.writestr(
                "a.xml", b"Synthetic descriptor data"
            )

        original = buffer.getvalue()

        central = original.index(CENTRAL_SIGNATURE)
        descriptor = central - 16

        self.assertEqual(
            original[descriptor:descriptor + 4],
            bytes.fromhex("504b0708"),
        )

        payload = bytearray(
            original[:descriptor]
            + original[descriptor + 4:]
        )

        end = payload.rfind(
            bytes.fromhex("504b0506")
        )

        struct.pack_into(
            "<I", payload, end + 16, central - 4
        )

        guard.validate_client_xlsx_archive(bytes(payload))

    def test_local_member_unexpected_gap(self):

        original = make_archive([("a.xml", b"data")])

        central = original.index(CENTRAL_SIGNATURE)

        payload = bytearray(
            original[:central]
            + b"gap"
            + original[central:]
        )

        end = payload.rfind(
            bytes.fromhex("504b0506")
        )

        struct.pack_into(
            "<I", payload, end + 16, central + 3
        )

        self.reject(
            bytes(payload),
            "Invalid Excel archive data."
        )

    def test_local_preflight_before_member_open(self):

        payload = bytearray(
            make_archive([("a.xml", b"data")])
        )

        struct.pack_into(
            "<H", payload, 8, 8
        )

        with patch.object(
            guard.zipfile.ZipFile, "open"
        ) as opener:

            self.reject(
                bytes(payload),
                "Invalid Excel archive data."
            )

            opener.assert_not_called()


    def _compressed_stream_fixture(
        self,
        data,
        method=zipfile.ZIP_DEFLATED,
        encoded=None,
        declared_size=None,
        declared_crc=None,
    ):
        import zlib

        original = make_archive(
            [("stream.xml", data)],
            method,
        )

        end = len(original) - 22

        self.assertEqual(
            original[end:end + 4],
            bytes.fromhex("504b0506"),
        )

        central = struct.unpack_from(
            "<I", original, end + 16
        )[0]

        filename_size, extra_size = struct.unpack_from(
            "<HH", original, 26
        )

        start = 30 + filename_size + extra_size

        if encoded is None:
            encoded = original[start:central]

        if declared_size is None:
            declared_size = len(data)

        if declared_crc is None:
            declared_crc = zlib.crc32(data)

        payload = bytearray(
            original[:start]
            + encoded
            + original[central:]
        )

        new_central = start + len(encoded)
        new_end = len(payload) - 22

        struct.pack_into(
            "<III", payload, 14,
            declared_crc,
            len(encoded),
            declared_size,
        )

        struct.pack_into(
            "<III", payload, new_central + 16,
            declared_crc,
            len(encoded),
            declared_size,
        )

        struct.pack_into(
            "<I", payload, new_end + 16,
            new_central,
        )

        return bytes(payload)

    def test_stream_valid_empty_and_multichunk_members(self):

        for method in (
            zipfile.ZIP_STORED,
            zipfile.ZIP_DEFLATED,
        ):

            for data in (
                b"",
                b"a",
                bytes(range(256)) * 1024,
            ):

                with self.subTest(
                    method=method,
                    size=len(data),
                ):

                    payload = self._compressed_stream_fixture(
                        data, method=method
                    )

                    guard.validate_client_xlsx_archive(
                        payload
                    )

    def test_stream_bounded_decompressor_output(self):

        import zlib

        payload = self._compressed_stream_fixture(
            b"a" * 100000
        )

        with zipfile.ZipFile(
            io.BytesIO(payload), "r"
        ) as archive:
            member = archive.infolist()[0]

        original_factory = zlib.decompressobj

        requested = []
        returned = []

        class CheckedDecoder:

            def __init__(self, *args, **kwargs):
                self.inner = original_factory(
                    *args, **kwargs
                )

            def __getattr__(self, name):
                return getattr(self.inner, name)

            def decompress(self, data, max_length=0):

                requested.append(
                    (len(data), max_length)
                )

                output = self.inner.decompress(
                    data, max_length
                )

                returned.append(len(output))

                return output

            def flush(self, *args, **kwargs):
                raise AssertionError(
                    "Unexpected decompressor flush."
                )

        with patch.object(
            guard, "CLIENT_XLSX_READ_CHUNK", 17
        ):

            with patch.object(
                guard.zlib,
                "decompressobj",
                CheckedDecoder,
            ):

                guard._verify_member_stream(
                    payload, member
                )

        self.assertGreater(len(requested), 1)

        self.assertTrue(
            all(
                input_size <= 17
                and 0 < output_limit <= 17
                for input_size, output_limit
                in requested
            )
        )

        self.assertTrue(
            all(size <= 17 for size in returned)
        )

        self.assertEqual(
            sum(returned), 100000
        )

    def test_stream_declared_size_mismatch(self):

        import zlib

        data = b"Synthetic stream verification data"

        for size in (
            0,
            len(data) - 1,
            len(data) + 1,
        ):

            with self.subTest(size=size):

                payload = self._compressed_stream_fixture(
                    data,
                    declared_size=size,
                    declared_crc=zlib.crc32(data[:size]),
                )

                self.reject(
                    payload,
                    "Invalid Excel archive data."
                )

    def test_stream_truncated_deflate_rejected(self):

        import zlib

        data = bytes(range(256)) * 8

        encoded = zlib.compress(
            data, wbits=-15
        )

        valid = self._compressed_stream_fixture(
            data, encoded=encoded
        )

        guard.validate_client_xlsx_archive(valid)

        for truncated in (
            encoded[:-1],
            encoded[:len(encoded) // 2],
            b"",
        ):

            with self.subTest(
                compressed_size=len(truncated)
            ):

                self.reject(
                    self._compressed_stream_fixture(
                        data,
                        encoded=truncated,
                    ),
                    "Invalid Excel archive data."
                )

    def test_stream_unexpected_trailing_data(self):

        import zlib

        data = b"Synthetic stream data"

        encoded = zlib.compress(
            data, wbits=-15
        )

        for trailing in (
            b"Unexpected bytes",
            zlib.compress(
                b"Second stream", wbits=-15
            ),
        ):

            with self.subTest(
                trailing_size=len(trailing)
            ):

                self.reject(
                    self._compressed_stream_fixture(
                        data,
                        encoded=encoded + trailing,
                    ),
                    "Invalid Excel archive data."
                )

    def test_stream_stored_size_consistency(self):

        data = b"Synthetic stored data"

        for size in (
            len(data) - 1,
            len(data) + 1,
        ):

            with self.subTest(size=size):

                self.reject(
                    self._compressed_stream_fixture(
                        data,
                        method=zipfile.ZIP_STORED,
                        declared_size=size,
                    ),
                    "Invalid Excel archive data."
                )

    def test_stream_integrity_before_zip_member_open(self):

        import zlib

        data = b"Synthetic CRC integrity data"

        payload = self._compressed_stream_fixture(
            data,
            declared_crc=zlib.crc32(data) ^ 1,
        )

        with patch.object(
            guard.zipfile.ZipFile, "open"
        ) as opener:

            self.reject(
                payload,
                "Invalid Excel archive data."
            )

            opener.assert_not_called()

if __name__ == "__main__":
    unittest.main()
