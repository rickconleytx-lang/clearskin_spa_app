import ast
import csv
import io
import unittest

from datetime import date, datetime
from pathlib import Path
from unittest.mock import MagicMock

from werkzeug.datastructures import FileStorage


ROOT = Path(__file__).resolve().parents[1]


class SyntheticImportError(Exception):
    pass


class ClientCsvParserTests(unittest.TestCase):

    @classmethod
    def setUpClass(cls):

        path = ROOT / "services/import_service.py"

        names = {
            "_clean_cell_value",
            "_trim_trailing_empty",
            "validate_import_upload",
            "_parse_csv",
            "_parse_client_csv",
            "parse_import_upload",
            "create_import_run",
        }

        selected = [
            node for node in ast.parse(path.read_text()).body
            if isinstance(node, ast.FunctionDef)
            and node.name in names
        ]

        if {node.name for node in selected} != names:
            raise RuntimeError(
                "Expected parser functions missing."
            )

        cls.namespace = {
            "csv": csv,
            "io": io,
            "Path": Path,
            "datetime": datetime,
            "date": date,
            "ImportServiceError": SyntheticImportError,
            "IMPORT_MAX_BYTES": 10 * 1024 * 1024,
            "IMPORT_MAX_ROWS": 25000,
            "IMPORT_MAX_COLUMNS": 200,
            "IMPORT_ALLOWED_EXTENSIONS": {"csv", "xlsx"},
        }

        exec(
            compile(
                ast.Module(
                    body=selected,
                    type_ignores=[],
                ),
                str(path),
                "exec",
            ),
            cls.namespace,
        )

    def parse(self, payload, protected=True):

        # FileStorage is not a context manager.
        # Manage the underlying memory stream instead.
        with io.BytesIO(payload) as stream:

            upload = FileStorage(
                stream=stream,
                filename="synthetic.csv",
            )

            result = self.namespace[
                "parse_import_upload"
            ](
                upload,
                protected_client=protected,
            )

            self.assertEqual(stream.tell(), 0)

            return result

    def test_existing_valid_csv_semantics_preserved(self):

        for payload in (
            b"First Name,,Notes\r\n"
            b'Synthetic,,"One, two"\r\n'
            b"\r\n"
            b"Another\r\n",

            (
                "\ufeffFirst Name,Notes\r\n"
                'Jos\u00e9,"First line\r\nSecond line"\r\n'
            ).encode("utf-8"),

            (
                "First Name,Notes\n"
                "Synthetic,Caf\u00e9\n"
            ).encode("cp1252"),

            b"First Name,Notes\n",
        ):

            with self.subTest(payload_size=len(payload)):
                self.assertEqual(
                    self.parse(payload),
                    self.parse(payload, protected=False),
                )

    def test_exact_data_row_limit(self):

        payload = (
            b"Name\n"
            + b"Synthetic\n" * 25000
        )

        result = self.parse(payload)

        self.assertEqual(result["row_count"], 25000)

        self.assertEqual(
            result["rows"][-1]["row_number"],
            25001,
        )

        with self.assertRaisesRegex(
            SyntheticImportError,
            "25,000 data rows",
        ):
            self.parse(payload + b"Extra\n")

    def test_column_limit(self):

        headers = ",".join(
            f"H{index}" for index in range(200)
        ).encode("ascii")

        result = self.parse(
            headers + b"\nSynthetic\n"
        )

        self.assertEqual(result["column_count"], 200)

        self.assertEqual(
            len(result["rows"][0]["values"]),
            200,
        )

        for payload in (
            headers + b",Extra\nSynthetic\n",
            headers + b"\n" + b"x," * 200 + b"x\n",
            b"Name\n" + b"x," + b"," * 199 + b"\n",
        ):

            with self.assertRaisesRegex(
                SyntheticImportError,
                "200 columns",
            ):
                self.parse(payload)

    def test_cell_budget_includes_padding(self):

        headers = ",".join(
            f"H{index}" for index in range(200)
        ).encode("ascii")

        payload = (
            headers + b"\n"
            + b"Synthetic\n" * 5000
        )

        result = self.parse(payload)

        self.assertEqual(
            result["row_count"]
            * result["column_count"],
            1000000,
        )

        del result

        with self.assertRaisesRegex(
            SyntheticImportError,
            "1,000,000 data cells",
        ):
            self.parse(payload + b"Extra\n")

    def test_malformed_csv_rejected_safely(self):

        for payload in (
            b'Name,Notes\nSynthetic,"Unclosed',
            b'Name,Notes\nSynthetic,"Closed"x\n',
            b"Name\nSynthetic\x00\n",
            b"\n\n",
            b"Name\nSynthetic,Extra\n",
        ):

            with self.subTest(payload_size=len(payload)):

                with self.assertRaises(
                    SyntheticImportError
                ) as captured:

                    self.parse(payload)

                self.assertNotIn(
                    "Synthetic",
                    str(captured.exception),
                )

                self.assertIsNone(
                    captured.exception.__cause__
                )

        # Ordinary backslash text must remain valid.
        result = self.parse(
            b"Name,Notes\nSynthetic,Literal\\x00\n"
        )

        self.assertEqual(
            result["rows"][0]["values"][1],
            "Literal\\x00",
        )

    def test_logical_record_size_limit(self):

        payload = (
            b"Name\n"
            + b"," * (1024 * 1024)
            + b"\n"
        )

        with self.assertRaisesRegex(
            SyntheticImportError,
            "record exceeds",
        ):
            self.parse(payload)

        multiline = (
            b'Name,Notes\nSynthetic,"'
            + (b"x" * 1000 + b"\n") * 1100
            + b'"\n'
        )

        with self.assertRaises(SyntheticImportError):
            self.parse(multiline)

    def test_blank_record_work_limit(self):

        payload = (
            b"Name\n"
            + b"\n" * 99998
            + b"Synthetic\n"
        )

        result = self.parse(payload)

        self.assertEqual(result["row_count"], 1)

        with self.assertRaisesRegex(
            SyntheticImportError,
            "including blank rows",
        ):
            self.parse(payload + b"\n")

    def test_upload_byte_limit_preserved(self):

        with self.assertRaisesRegex(
            SyntheticImportError,
            "10 MB",
        ):
            self.parse(
                b"x" * (10 * 1024 * 1024 + 1)
            )

    def test_nonclient_parser_unchanged(self):

        payload = b"Name\nSynthetic," + b"," * 200 + b"\n"

        result = self.parse(
            payload,
            protected=False,
        )

        self.assertEqual(
            result["rows"][0]["values"],
            ["Synthetic"],
        )

        with self.assertRaises(SyntheticImportError):
            self.parse(payload)

    def test_creation_dispatch_before_database_access(self):
        namespace = self.namespace
        actual_parser = namespace["parse_import_upload"]
        names = (
            "get_import_profile",
            "get_db_connection",
        )

        original = {
            name: namespace.get(name)
            for name in names
        }

        try:
            for entity in (
                "clients", "income", "expenses",
                "appointments", "peachpos_income",
            ):
                with self.subTest(entity=entity):
                    events = []

                    conn = MagicMock()
                    conn.closed = 0
                    conn.autocommit = False

                    cur = conn.cursor.return_value
                    cur.closed = False
                    cur.connection = conn
                    cur.fetchone.return_value = (True,)

                    def get_connection():
                        events.append("database")
                        return conn

                    def execute(statement, parameters):
                        self.assertIn(
                            "pg_try_advisory_xact_lock",
                            statement,
                        )
                        events.append("reservation")

                    cur.execute.side_effect = execute

                    def parse(*args, **kwargs):
                        events.append("parser")
                        raise SyntheticImportError(
                            "Synthetic parser stop."
                        )

                    probe = MagicMock(side_effect=parse)
                    database = MagicMock(
                        side_effect=get_connection
                    )

                    namespace.update({
                        "parse_import_upload": probe,
                        "get_import_profile": lambda value: {
                            "entity_type": value,
                        },
                        "get_db_connection": database,
                    })

                    upload = object()

                    with self.assertRaisesRegex(
                        SyntheticImportError,
                        "Synthetic parser stop",
                    ):
                        namespace["create_import_run"](
                            upload,
                            spa_id=101,
                            business_unit_id=401,
                            entity_type=entity,
                        )

                    if entity == "clients":
                        probe.assert_called_once_with(
                            upload, protected_client=True
                        )
                        self.assertEqual(events, [
                            "database",
                            "reservation",
                            "parser",
                        ])
                        conn.rollback.assert_called_once()
                        cur.close.assert_called_once()
                        conn.close.assert_called_once()

                    else:
                        probe.assert_called_once_with(upload)
                        self.assertEqual(events, ["parser"])
                        database.assert_not_called()

                    conn.commit.assert_not_called()

        finally:
            namespace["parse_import_upload"] = actual_parser

            for name, value in original.items():
                if value is None:
                    namespace.pop(name, None)
                else:
                    namespace[name] = value


if __name__ == "__main__":
    unittest.main()
