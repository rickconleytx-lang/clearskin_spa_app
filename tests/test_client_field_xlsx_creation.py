"""Real XLSX parsing and encryption with mocked persistence."""

import ast
import base64
import hashlib
import io
import json
import unittest

from datetime import datetime
from unittest.mock import MagicMock, patch

import openpyxl

from psycopg2.extras import Json
from werkzeug.datastructures import FileStorage

from services.client_field_crypto import (
    ClientFieldCryptoError,
    generate_encryption_key,
)

from services.client_field_key_config import (
    parse_client_field_key_config,
)

from services.client_import_crypto import (
    decrypt_import_payload,
)

from services.client_import_metadata_crypto import (
    decrypt_import_metadata,
)

from test_client_field_xlsx_import import (
    ROOT,
    parser_namespace,
    runtime,
)

from test_client_field_xlsx_reader import (
    fixture,
    mutate_part,
    set_value,
)


PRIVATE_FILENAME = "SYNTHETIC_PRIVATE_FILENAME.xlsx"
PRIVATE_HEADER = "SYNTHETIC_PRIVATE_HEADER"
PRIVATE_VALUE = "SYNTHETIC_PRIVATE_VALUE"
PRIVATE_OPTION = "SYNTHETIC_PRIVATE_OPTION"

HEADERS = [
    PRIVATE_HEADER,
    "Date",
    "Reference",
]

EXPECTED_ROWS = [
    [
        PRIVATE_VALUE,
        "2026-12-07T10:30:00",
        "000001",
    ],
    [
        PRIVATE_VALUE + "_SECOND",
        "2026-12-08T11:45:00",
        "000002",
    ],
]


def workbook_payload():

    workbook = openpyxl.Workbook()

    try:

        sheet = workbook.active

        sheet.append(HEADERS)

        sheet.append([
            PRIVATE_VALUE,
            datetime(2026, 12, 7, 10, 30),
            "000001",
        ])

        sheet.append([
            PRIVATE_VALUE + "_SECOND",
            datetime(2026, 12, 8, 11, 45),
            "000002",
        ])

        output = io.BytesIO()

        workbook.save(output)

        return output.getvalue()

    finally:

        workbook.close()


class ClientXlsxCreationTests(unittest.TestCase):

    def setUp(self):

        self.conn = MagicMock()

        self.conn.autocommit = False

        self.cur = self.conn.cursor.return_value
        self.cur.mogrify.return_value = (
            b"INSERT INTO synthetic_mock_rows VALUES (1)"
        )
        self.conn.closed = 0
        self.cur.closed = False
        self.cur.connection = self.conn

        self.database = MagicMock(
            return_value=self.conn
        )

        self.config = parse_client_field_key_config(
            json.dumps({
                "xlsx-creation-test":
                    base64.urlsafe_b64encode(
                        generate_encryption_key()
                    ).decode("ascii"),
            }),
            "xlsx-creation-test",
        )

        self.context = {
            "spa_id": 101,
            "business_unit_id": 401,
            "import_run_id": 301,
            "config": self.config,
        }

        self.options = {
            "synthetic_option": PRIVATE_OPTION,
        }

        self.mapping = [{
            "source_index": 0,
            "source_header": PRIVATE_HEADER,
            "target_key": "first_name",
        }]

        self.ns = parser_namespace()

        self.error = self.ns["ImportServiceError"]

        self.ns.update({
            "hashlib": hashlib,
            "Json": Json,
            "get_db_connection": self.database,
            "get_import_profile": lambda entity: {
                "entity_type": entity,
                "display_name": "Synthetic import",
            },
            "get_workspace_import_profile":
                lambda *args, **kwargs: {},
            "suggest_import_mapping":
                lambda *args, **kwargs: self.mapping,
        })

        source = (
            ROOT / "services/import_service.py"
        ).read_text(encoding="utf-8")

        selected = [
            node for node in ast.parse(source).body
            if isinstance(node, ast.FunctionDef)
            and node.name == "create_import_run"
        ]

        self.assertEqual(len(selected), 1)

        exec(
            compile(
                ast.Module(
                    body=selected,
                    type_ignores=[],
                ),
                "<synthetic-xlsx-creation>",
                "exec",
            ),
            self.ns,
        )

        self.create = self.ns["create_import_run"]

        readiness = patch(
            "services.client_field_readiness."
            "require_client_encryption_ready",
            return_value=self.config,
        )

        self.readiness = readiness.start()

        self.addCleanup(readiness.stop)


    def create_run(
        self,
        payload=None,
        entity="clients",
        fetch_results=None,
    ):

        if payload is None:
            payload = workbook_payload()

        if fetch_results is None:

            fetch_results = (
                [None, (301,), (301,)]
                if entity == "clients"
                else [None, (301,)]
            )

        if entity == "clients":
            fetch_results = [(True,), *fetch_results]

        self.cur.fetchone.side_effect = fetch_results

        incoming = FileStorage(
            stream=io.BytesIO(payload),
            filename=PRIVATE_FILENAME,
        )

        try:

            return self.create(
                incoming,
                spa_id=101,
                business_unit_id=401,
                entity_type=entity,
                requested_by=901,
                options=self.options,
            )

        finally:

            incoming.close()


    def run_insert(self):

        matches = [
            call.args
            for call in self.cur.execute.call_args_list
            if (isinstance(call.args[0], str) and "INSERT INTO import_runs" in call.args[0])
        ]

        self.assertEqual(len(matches), 1)

        return matches[0]


    def assert_no_plaintext(self, parameters):

        actual = [
            item.adapted if isinstance(item, Json)
            else item
            for item in parameters
        ]

        serialized = json.dumps(
            actual,
            default=str,
        )

        self.assertNotIn(
            "SYNTHETIC_PRIVATE",
            serialized,
        )


    def assert_rolled_back(self):

        self.conn.rollback.assert_called_once()
        self.conn.commit.assert_not_called()
        self.cur.executemany.assert_not_called()
        self.cur.mogrify.assert_not_called()
        self.cur.close.assert_called_once()
        self.conn.close.assert_called_once()


    def assert_safe_failure(self, captured):

        self.assertEqual(
            str(captured.exception),
            "Protected Client import could not be created.",
        )

        self.assertNotIn(
            "SYNTHETIC_PRIVATE",
            str(captured.exception),
        )


    def test_real_xlsx_creation_encrypts_metadata_and_rows(self):

        payload = workbook_payload()

        events = []

        actual_reader = runtime.read_client_xlsx_rows_isolated

        def read_workbook(data):

            events.append("reader-start")

            rows = actual_reader(data)

            events.append("reader-complete")

            return rows

        def get_connection():

            events.append("database")

            return self.conn

        self.database.side_effect = get_connection

        def record_reservation(statement, *args):
            if (isinstance(statement, str) and "pg_try_advisory_xact_lock" in statement):
                events.append("reservation")

        self.cur.execute.side_effect = record_reservation

        with patch.object(
            runtime,
            "read_client_xlsx_rows_isolated",
            side_effect=read_workbook,
        ) as isolated:

            result = self.create_run(payload)

            isolated.assert_called_once_with(payload)

        self.assertEqual(events, [
            "database",
            "reservation",
            "reader-start",
            "reader-complete",
        ])

        self.assertEqual(result["import_run_id"], 301)
        self.assertEqual(result["entity_type"], "clients")
        self.assertEqual(result["extension"], "xlsx")
        self.assertEqual(result["filename"], PRIVATE_FILENAME)
        self.assertEqual(result["headers"], HEADERS)
        self.assertEqual(result["row_count"], 2)
        self.assertEqual(result["run_status"], "mapping")

        self.assertEqual(
            result["source_size_bytes"],
            len(payload),
        )

        self.assertEqual(
            result["source_sha256"],
            hashlib.sha256(payload).hexdigest(),
        )

        statement, parameters = self.run_insert()

        self.assertIn(
            "Protected client import",
            statement,
        )

        self.assertEqual(parameters[0:4], (
            301, 101, 401, "clients",
        ))

        self.assertEqual(parameters[4], "xlsx")
        self.assertEqual(parameters[5], len(payload))

        self.assertEqual(
            parameters[6],
            hashlib.sha256(payload).hexdigest(),
        )

        self.assert_no_plaintext(parameters)

        self.assertEqual(
            decrypt_import_metadata(
                parameters[-1].adapted,
                storage_state=1,
                **self.context,
            ),
            {
                "source_filename": PRIVATE_FILENAME,
                "mapping_json": {
                    "headers": HEADERS,
                    "suggestions": self.mapping,
                },
                "options_json": self.options,
            },
        )

        row_statement, records = (
            self.staged_row_parameters()
        )

        self.assertIn(
            "client_import_metadata_state",
            row_statement,
        )

        self.assertEqual(len(records), 2)

        for index, record in enumerate(records):

            number = index + 2

            self.assertEqual(len(record), 9)

            self.assertEqual(
                record[:4],
                (301, 101, 401, number),
            )

            self.assertEqual(record[6:8], (1, 1))

            self.assert_no_plaintext(record)

            self.assertEqual(
                decrypt_import_payload(
                    record[4].adapted,
                    storage_state=1,
                    source_row_number=number,
                    column="source_data",
                    **self.context,
                ),
                {"values": EXPECTED_ROWS[index]},
            )

            self.assertEqual(
                decrypt_import_payload(
                    record[5].adapted,
                    storage_state=1,
                    source_row_number=number,
                    column="mapped_data",
                    **self.context,
                ),
                {},
            )

            self.assertEqual(
                decrypt_import_metadata(
                    record[8].adapted,
                    storage_state=1,
                    source_row_number=number,
                    **self.context,
                ),
                {
                    "validation_errors": [],
                    "duplicate_details": {},
                    "error_message": None,
                },
            )

        self.database.assert_called_once()
        self.readiness.assert_called_once()
        self.conn.commit.assert_called_once()
        self.conn.rollback.assert_not_called()
        self.cur.close.assert_called_once()
        self.conn.close.assert_called_once()


    def test_invalid_workbook_rejected_before_database(self):
        with self.assertRaises(self.error):
            self.create_run(b"Invalid synthetic workbook")

        self.database.assert_called_once()
        self.readiness.assert_not_called()
        self.cur.execute.assert_called_once()

        self.assertIn(
            "pg_try_advisory_xact_lock",
            self.cur.execute.call_args.args[0],
        )

        self.cur.executemany.assert_not_called()
        self.cur.mogrify.assert_not_called()
        self.assert_rolled_back()


    def test_invalid_date_rejected_before_database(self):
        payload = mutate_part(
            fixture(),
            "xl/worksheets/sheet1.xml",
            lambda root: set_value(
                root, "B2", "1e100"
            ),
        )

        with self.assertRaisesRegex(
            self.error,
            "Invalid Excel date or time serial value",
        ):
            self.create_run(payload)

        self.database.assert_called_once()
        self.readiness.assert_not_called()
        self.cur.execute.assert_called_once()

        self.assertIn(
            "pg_try_advisory_xact_lock",
            self.cur.execute.call_args.args[0],
        )

        self.cur.executemany.assert_not_called()
        self.cur.mogrify.assert_not_called()
        self.assert_rolled_back()


    def test_duplicate_xlsx_rejected_before_sequence_use(self):

        with self.assertRaisesRegex(
            self.error,
            "This exact file has already been uploaded",
        ):

            self.create_run(
                fetch_results=[(299, "ready")]
            )

        statements = [
            call.args[0]
            for call in self.cur.execute.call_args_list
        ]

        self.assertFalse(
            any("nextval" in sql for sql in statements)
        )

        self.assertFalse(
            any(
                "INSERT INTO import_runs" in sql
                for sql in statements
            )
        )

        self.assert_rolled_back()


    def test_metadata_encryption_failure_rolls_back(self):

        with patch(
            "services.client_import_metadata_crypto."
            "encrypt_import_metadata",
            side_effect=ClientFieldCryptoError(
                "SYNTHETIC_PRIVATE_ERROR"
            ),
        ):

            with self.assertRaises(self.error) as captured:

                self.create_run()

        self.assert_safe_failure(captured)

        self.assertFalse(any(
            (isinstance(call.args[0], str) and "INSERT INTO import_runs" in call.args[0])
            for call in self.cur.execute.call_args_list
        ))

        self.assert_rolled_back()


    def test_row_encryption_failure_rolls_back(self):

        with patch(
            "services.client_import_crypto."
            "encrypt_import_payload",
            side_effect=ClientFieldCryptoError(
                "SYNTHETIC_PRIVATE_ERROR"
            ),
        ):

            with self.assertRaises(self.error) as captured:

                self.create_run()

        self.assert_safe_failure(captured)

        self.run_insert()

        self.assert_rolled_back()


    def test_nonclient_xlsx_creation_preserved(self):

        payload = workbook_payload()

        for entity in (
            "income",
            "expenses",
            "appointments",
            "peachpos_income",
        ):

            with self.subTest(entity=entity):

                self.conn.reset_mock()
                self.cur.reset_mock()
                self.database.reset_mock()
                self.readiness.reset_mock()

                with patch.object(
                    runtime,
                    "read_client_xlsx_rows_isolated",
                    side_effect=AssertionError(
                        "Non-Client import reached protected reader."
                    ),
                ) as protected:

                    result = self.create_run(
                        payload,
                        entity=entity,
                    )

                    protected.assert_not_called()

                self.assertEqual(
                    result["entity_type"],
                    entity,
                )

                statement, parameters = self.run_insert()

                self.assertNotIn(
                    "client_import_metadata",
                    statement,
                )

                self.assertIn(
                    PRIVATE_FILENAME,
                    parameters,
                )

                _, records = (
                    self.cur.executemany.call_args.args
                )

                self.assertEqual(len(records), 2)

                for index, record in enumerate(records):

                    self.assertEqual(len(record), 5)

                    self.assertEqual(
                        record[4].adapted,
                        {"values": EXPECTED_ROWS[index]},
                    )

                self.readiness.assert_not_called()
                self.conn.commit.assert_called_once()
                self.conn.rollback.assert_not_called()


    def test_autocommit_connection_rejected(self):

        self.conn.autocommit = True

        with self.assertRaises(self.error) as captured:

            self.create_run()

        self.assert_safe_failure(captured)

        self.readiness.assert_not_called()
        self.cur.execute.assert_not_called()

        self.assert_rolled_back()


    def test_busy_reservation_rejects_before_reader(self):
        from services.client_import_admission import (
            CLIENT_IMPORT_BUSY_MESSAGE,
        )

        def busy_query(*args, **kwargs):
            self.cur.fetchone.side_effect = None
            self.cur.fetchone.return_value = (False,)

        self.cur.execute.side_effect = busy_query

        with patch.object(
            runtime, "read_client_xlsx_rows_isolated"
        ) as reader:
            with self.assertRaises(self.error) as captured:
                self.create_run()

        self.assertEqual(
            str(captured.exception),
            CLIENT_IMPORT_BUSY_MESSAGE,
        )

        reader.assert_not_called()
        self.readiness.assert_not_called()
        self.cur.execute.assert_called_once()
        self.cur.executemany.assert_not_called()
        self.cur.mogrify.assert_not_called()
        self.assert_rolled_back()

    def test_reservation_query_failure_rejects_before_reader(self):
        self.cur.execute.side_effect = RuntimeError(
            "SYNTHETIC_PRIVATE_DATABASE_ERROR"
        )

        with patch.object(
            runtime, "read_client_xlsx_rows_isolated"
        ) as reader:
            with self.assertRaises(self.error) as captured:
                self.create_run()

        self.assert_safe_failure(captured)
        reader.assert_not_called()
        self.readiness.assert_not_called()
        self.cur.executemany.assert_not_called()
        self.cur.mogrify.assert_not_called()
        self.assert_rolled_back()

    def test_connection_failure_rejects_before_reader(self):
        self.database.side_effect = RuntimeError(
            "SYNTHETIC_PRIVATE_DATABASE_ERROR"
        )

        with patch.object(
            runtime, "read_client_xlsx_rows_isolated"
        ) as reader:
            with self.assertRaises(self.error) as captured:
                self.create_run()

        self.assert_safe_failure(captured)
        reader.assert_not_called()
        self.readiness.assert_not_called()
        self.cur.execute.assert_not_called()
        self.conn.commit.assert_not_called()

    def test_cursor_failure_closes_connection(self):
        self.conn.cursor.side_effect = RuntimeError(
            "SYNTHETIC_PRIVATE_DATABASE_ERROR"
        )

        with patch.object(
            runtime, "read_client_xlsx_rows_isolated"
        ) as reader:
            with self.assertRaises(self.error) as captured:
                self.create_run()

        self.assert_safe_failure(captured)
        reader.assert_not_called()
        self.readiness.assert_not_called()
        self.conn.rollback.assert_called_once()
        self.conn.close.assert_called_once()
        self.conn.commit.assert_not_called()

    def test_staging_commit_failure_rolls_back(self):
        self.conn.commit.side_effect = RuntimeError(
            "SYNTHETIC_PRIVATE_DATABASE_ERROR"
        )

        with self.assertRaises(self.error) as captured:
            self.create_run()

        self.assert_safe_failure(captured)
        self.conn.commit.assert_called_once()
        self.conn.rollback.assert_called_once()
        self.cur.close.assert_called_once()
        self.conn.close.assert_called_once()


    def test_busy_rollback_failure_preserves_safe_message(self):
        from services.client_import_admission import (
            CLIENT_IMPORT_BUSY_MESSAGE,
        )

        def busy_query(*args, **kwargs):
            self.cur.fetchone.side_effect = None
            self.cur.fetchone.return_value = (False,)

        self.cur.execute.side_effect = busy_query

        self.conn.rollback.side_effect = RuntimeError(
            "SYNTHETIC_PRIVATE_ROLLBACK_ERROR"
        )

        with self.assertLogs(
            "psp.client_import", level="WARNING"
        ) as logs:

            with patch.object(
                runtime, "read_client_xlsx_rows_isolated"
            ) as reader:

                with self.assertRaises(self.error) as captured:
                    self.create_run()

        self.assertEqual(
            str(captured.exception),
            CLIENT_IMPORT_BUSY_MESSAGE,
        )

        reader.assert_not_called()
        self.conn.rollback.assert_called_once()
        self.cur.close.assert_called_once()
        self.conn.close.assert_called_once()
        self.conn.commit.assert_not_called()

        self.assertIn("rollback", " ".join(logs.output))
        self.assertNotIn(
            "SYNTHETIC_PRIVATE", " ".join(logs.output)
        )

    def test_parser_error_survives_multiple_cleanup_failures(self):
        self.conn.rollback.side_effect = RuntimeError(
            "SYNTHETIC_PRIVATE_ROLLBACK_ERROR"
        )

        self.cur.close.side_effect = RuntimeError(
            "SYNTHETIC_PRIVATE_CURSOR_ERROR"
        )

        with self.assertLogs(
            "psp.client_import", level="WARNING"
        ) as logs:

            with self.assertRaises(self.error) as captured:
                self.create_run(b"Invalid synthetic workbook")

        self.assertNotIn(
            "SYNTHETIC_PRIVATE", str(captured.exception)
        )

        self.conn.rollback.assert_called_once()
        self.cur.close.assert_called_once()
        self.conn.close.assert_called_once()
        self.conn.commit.assert_not_called()
        self.cur.executemany.assert_not_called()
        self.cur.mogrify.assert_not_called()

        self.assertEqual(len(logs.output), 2)
        self.assertNotIn(
            "SYNTHETIC_PRIVATE", " ".join(logs.output)
        )

    def test_commit_and_rollback_failure_containment(self):
        self.conn.commit.side_effect = RuntimeError(
            "SYNTHETIC_PRIVATE_COMMIT_ERROR"
        )

        self.conn.rollback.side_effect = RuntimeError(
            "SYNTHETIC_PRIVATE_ROLLBACK_ERROR"
        )

        with self.assertLogs(
            "psp.client_import", level="WARNING"
        ) as logs:

            with self.assertRaises(self.error) as captured:
                self.create_run()

        self.assertEqual(
            str(captured.exception),
            "Protected Client import could not be created.",
        )

        self.conn.commit.assert_called_once()
        self.conn.rollback.assert_called_once()
        self.cur.close.assert_called_once()
        self.conn.close.assert_called_once()

        self.assertNotIn(
            "SYNTHETIC_PRIVATE", " ".join(logs.output)
        )

    def test_committed_import_survives_cursor_close_failure(self):
        self.cur.close.side_effect = RuntimeError(
            "SYNTHETIC_PRIVATE_CURSOR_ERROR"
        )

        with self.assertLogs(
            "psp.client_import", level="WARNING"
        ) as logs:

            result = self.create_run()

        self.assertEqual(result["import_run_id"], 301)

        self.conn.commit.assert_called_once()
        self.conn.rollback.assert_not_called()
        self.cur.close.assert_called_once()
        self.conn.close.assert_called_once()

        self.assertIn("cursor close", " ".join(logs.output))
        self.assertNotIn(
            "SYNTHETIC_PRIVATE", " ".join(logs.output)
        )

    def test_committed_import_survives_connection_close_failure(self):
        self.conn.close.side_effect = RuntimeError(
            "SYNTHETIC_PRIVATE_CONNECTION_ERROR"
        )

        with self.assertLogs(
            "psp.client_import", level="WARNING"
        ) as logs:

            result = self.create_run()

        self.assertEqual(result["import_run_id"], 301)

        self.conn.commit.assert_called_once()
        self.conn.rollback.assert_not_called()
        self.cur.close.assert_called_once()
        self.conn.close.assert_called_once()

        self.assertIn(
            "connection close", " ".join(logs.output)
        )

        self.assertNotIn(
            "SYNTHETIC_PRIVATE", " ".join(logs.output)
        )


    def create_csv_fixture(self, payload, *, fetch_results=None):
        import io

        from werkzeug.datastructures import FileStorage

        if fetch_results is None:
            fetch_results = [
                (True,),
                None,
                (301,),
                (301,),
            ]

        self.cur.fetchone.side_effect = fetch_results

        upload = FileStorage(
            stream=io.BytesIO(payload),
            filename="synthetic-private-client.csv",
        )

        try:
            return self.create(
                upload,
                spa_id=101,
                business_unit_id=401,
                entity_type="clients",
                requested_by=901,
                options=self.options,
            )
        finally:
            upload.close()

    def test_real_csv_creation_encrypts_metadata_and_rows(self):
        import hashlib

        payload = (
            b"First Name,Reference\r\n"
            b"SYNTHETIC_CSV_PRIVATE,00123\r\n"
            b"SYNTHETIC_CSV_SECOND,00456\r\n"
        )

        parser = self.ns["_parse_client_csv"]

        events = []

        def record_execute(statement, *args):
            if (isinstance(statement, str) and "pg_try_advisory_xact_lock" in statement):
                events.append("reservation")

        def record_parser(*args, **kwargs):
            events.append("csv-parser")
            return parser(*args, **kwargs)

        self.cur.execute.side_effect = record_execute

        with patch.dict(
            self.ns,
            {"_parse_client_csv": record_parser},
        ):
            result = self.create_csv_fixture(payload)

        self.assertEqual(
            events[:2],
            ["reservation", "csv-parser"],
        )

        self.assertEqual(result["import_run_id"], 301)
        self.assertEqual(result["entity_type"], "clients")
        self.assertEqual(result["extension"], "csv")
        self.assertEqual(result["row_count"], 2)

        self.assertEqual(
            result["headers"],
            ["First Name", "Reference"],
        )

        self.assertEqual(
            result["source_size_bytes"],
            len(payload),
        )

        self.assertEqual(
            result["source_sha256"],
            hashlib.sha256(payload).hexdigest(),
        )

        statement, parameters = self.run_insert()

        self.assertIn(
            "Protected client import",
            statement,
        )

        self.assertNotIn(
            "synthetic-private-client.csv",
            repr(parameters),
        )

        recovered = decrypt_import_metadata(
            parameters[-1].adapted,
            storage_state=1,
            **self.context,
        )

        self.assertEqual(
            recovered["source_filename"],
            "synthetic-private-client.csv",
        )

        self.assertEqual(
            recovered["mapping_json"]["headers"],
            ["First Name", "Reference"],
        )

        self.assertEqual(
            recovered["options_json"],
            self.options,
        )

        _, records = self.staged_row_parameters()

        self.assertEqual(len(records), 2)

        expected = [
            ["SYNTHETIC_CSV_PRIVATE", "00123"],
            ["SYNTHETIC_CSV_SECOND", "00456"],
        ]

        for index, record in enumerate(records):

            row_number = index + 2

            self.assertEqual(len(record), 9)

            self.assertEqual(
                record[:4],
                (301, 101, 401, row_number),
            )

            self.assertEqual(record[6:8], (1, 1))

            self.assertNotIn(
                expected[index][0],
                repr(record),
            )

            row_context = {
                **self.context,
                "source_row_number": row_number,
            }

            self.assertEqual(
                decrypt_import_payload(
                    record[4].adapted,
                    storage_state=1,
                    column="source_data",
                    **row_context,
                ),
                {"values": expected[index]},
            )

            self.assertEqual(
                decrypt_import_payload(
                    record[5].adapted,
                    storage_state=1,
                    column="mapped_data",
                    **row_context,
                ),
                {},
            )

            self.assertEqual(
                decrypt_import_metadata(
                    record[8].adapted,
                    storage_state=1,
                    **row_context,
                ),
                {
                    "validation_errors": [],
                    "duplicate_details": {},
                    "error_message": None,
                },
            )

        self.readiness.assert_called_once()
        self.conn.commit.assert_called_once()
        self.conn.rollback.assert_not_called()
        self.cur.close.assert_called_once()
        self.conn.close.assert_called_once()

    def test_busy_csv_reservation_rejects_before_parser(self):
        from unittest.mock import MagicMock

        from services.client_import_admission import (
            CLIENT_IMPORT_BUSY_MESSAGE,
        )

        parser = MagicMock(
            side_effect=AssertionError(
                "CSV parsing must not start."
            )
        )

        with patch.dict(
            self.ns,
            {"_parse_client_csv": parser},
        ):

            with self.assertRaises(self.error) as captured:

                self.create_csv_fixture(
                    b"First Name\r\nSynthetic\r\n",
                    fetch_results=[(False,)],
                )

        self.assertEqual(
            str(captured.exception),
            CLIENT_IMPORT_BUSY_MESSAGE,
        )

        parser.assert_not_called()
        self.readiness.assert_not_called()
        self.cur.execute.assert_called_once()
        self.cur.executemany.assert_not_called()
        self.cur.mogrify.assert_not_called()

        self.assert_rolled_back()

    def test_invalid_csv_rolls_back_before_staging(self):

        payload = (
            b"First Name,Reference\r\n"
            b"Synthetic,\x00invalid\r\n"
        )

        with self.assertRaisesRegex(
            self.error,
            "The CSV file contains invalid characters",
        ):

            self.create_csv_fixture(payload)

        self.readiness.assert_not_called()
        self.cur.execute.assert_called_once()

        self.assertIn(
            "pg_try_advisory_xact_lock",
            self.cur.execute.call_args.args[0],
        )

        self.cur.executemany.assert_not_called()
        self.cur.mogrify.assert_not_called()

        self.assert_rolled_back()


    def staged_row_parameters(self):

        calls = self.cur.mogrify.call_args_list

        self.assertTrue(calls)

        statements = [
            item.args[0] for item in calls
        ]

        self.assertTrue(
            all(
                statement == statements[0]
                for statement in statements
            )
        )

        records = [
            item.args[1] for item in calls
        ]

        self.cur.executemany.assert_not_called()

        self.assertTrue(
            any(
                item.args
                and isinstance(item.args[0], bytes)
                for item in self.cur.execute.call_args_list
            )
        )

        return statements[0], records



    def test_later_csv_encryption_failure_rolls_back(self):

        from services import client_import_batch
        from services import client_import_crypto

        actual_encrypt = (
            client_import_crypto.encrypt_import_payload
        )

        def encrypt_then_fail(payload, **kwargs):

            if (
                kwargs.get("source_row_number") == 4
                and kwargs.get("column") == "source_data"
            ):

                raise ClientFieldCryptoError(
                    "SYNTHETIC_PRIVATE_LATER_ENCRYPTION_ERROR"
                )

            return actual_encrypt(payload, **kwargs)

        payload = (
            b"First Name\r\n"
            b"Synthetic One\r\n"
            b"Synthetic Two\r\n"
            b"Synthetic Three\r\n"
        )

        with patch.object(
            client_import_batch,
            "CLIENT_IMPORT_BATCH_MAX_ROWS",
            2,
        ), patch.object(
            client_import_crypto,
            "encrypt_import_payload",
            side_effect=encrypt_then_fail,
        ):

            with self.assertRaises(self.error) as captured:

                self.create_csv_fixture(payload)

        self.assert_safe_failure(captured)

        batch_calls = [
            item for item in self.cur.execute.call_args_list
            if item.args
            and isinstance(item.args[0], bytes)
        ]

        self.assertEqual(len(batch_calls), 1)
        self.assertEqual(self.cur.mogrify.call_count, 2)

        self.cur.executemany.assert_not_called()
        self.conn.commit.assert_not_called()
        self.conn.rollback.assert_called_once()
        self.cur.close.assert_called_once()
        self.conn.close.assert_called_once()

    def test_later_csv_batch_failure_rolls_back(self):

        from services import client_import_batch

        batches = []

        def fail_second_batch(statement, *args):

            if isinstance(statement, bytes):

                batches.append(statement)

                if len(batches) == 2:

                    raise RuntimeError(
                        "SYNTHETIC_PRIVATE_LATER_DATABASE_ERROR"
                    )

        self.cur.execute.side_effect = fail_second_batch

        payload = (
            b"First Name\r\n"
            b"Synthetic One\r\n"
            b"Synthetic Two\r\n"
            b"Synthetic Three\r\n"
            b"Synthetic Four\r\n"
            b"Synthetic Five\r\n"
        )

        with patch.object(
            client_import_batch,
            "CLIENT_IMPORT_BATCH_MAX_ROWS",
            2,
        ):

            with self.assertRaises(self.error) as captured:

                self.create_csv_fixture(payload)

        self.assert_safe_failure(captured)

        self.assertEqual(len(batches), 2)

        # The fifth row must not be serialized after
        # the second batch fails.
        self.assertEqual(self.cur.mogrify.call_count, 4)

        self.cur.executemany.assert_not_called()
        self.conn.commit.assert_not_called()
        self.conn.rollback.assert_called_once()
        self.cur.close.assert_called_once()
        self.conn.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
