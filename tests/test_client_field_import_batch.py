import importlib.util
import unittest

from pathlib import Path
from unittest.mock import MagicMock, call, patch


ROOT = Path(__file__).resolve().parents[1]

SPEC = importlib.util.spec_from_file_location(
    "_psp_client_import_batch_tests",
    ROOT / "services/client_import_batch.py",
)

batch = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(batch)


class ClientImportBatchTests(unittest.TestCase):

    def setUp(self):

        self.conn = MagicMock()
        self.conn.closed = 0
        self.conn.autocommit = False

        self.cur = self.conn.cursor.return_value
        self.cur.closed = False
        self.cur.connection = self.conn

        self.statement = (
            "INSERT INTO synthetic_rows VALUES (%s)"
        )

        # Synthetic rendered SQL representations.
        # Actual psycopg2 serialization will be tested
        # separately against disposable PostgreSQL.
        self.cur.mogrify.side_effect = (
            lambda statement, record: record[0]
        )

    def tearDown(self):

        self.conn.commit.assert_not_called()
        self.conn.rollback.assert_not_called()
        self.conn.close.assert_not_called()
        self.cur.close.assert_not_called()
        self.cur.executemany.assert_not_called()

    def stage(self, records):

        return batch.stage_encrypted_client_rows(
            self.conn,
            self.cur,
            self.statement,
            records,
        )

    def test_empty_iterable(self):

        self.stage(iter(()))

        self.cur.mogrify.assert_not_called()
        self.cur.execute.assert_not_called()

    def test_row_count_limit_and_final_remainder(self):

        records = [(b"A",)] * 205

        self.stage(iter(records))

        expected = [
            call(b";".join([b"A"] * 100)),
            call(b";".join([b"A"] * 100)),
            call(b";".join([b"A"] * 5)),
        ]

        self.assertEqual(
            self.cur.execute.call_args_list,
            expected,
        )

        self.assertEqual(
            self.cur.mogrify.call_count,
            205,
        )

    def test_byte_limit_includes_separator(self):

        with patch.object(
            batch,
            "CLIENT_IMPORT_BATCH_MAX_SQL_BYTES",
            10,
        ):

            self.stage([
                (b"12345",),
                (b"67890",),
            ])

        self.assertEqual(
            self.cur.execute.call_args_list,
            [
                call(b"12345"),
                call(b"67890"),
            ],
        )

    def test_exact_byte_boundary(self):

        limit = batch.CLIENT_IMPORT_BATCH_MAX_SQL_BYTES

        first = b"A" * (limit - 2)
        second = b"B"

        self.stage([
            (first,),
            (second,),
        ])

        self.cur.execute.assert_called_once_with(
            first + b";" + second
        )

        self.assertEqual(
            len(self.cur.execute.call_args.args[0]),
            limit,
        )

    def test_oversized_individual_row_is_isolated(self):

        limit = batch.CLIENT_IMPORT_BATCH_MAX_SQL_BYTES

        oversized = b"X" * (limit + 1)

        self.stage([
            (b"before",),
            (oversized,),
            (b"after",),
            (b"last",),
        ])

        self.assertEqual(
            self.cur.execute.call_args_list,
            [
                call(b"before"),
                call(oversized),
                call(b"after;last"),
            ],
        )

    def test_incremental_iterable_consumption(self):

        def records():

            yield (b"one",)
            yield (b"two",)

            # The first batch must have been inserted
            # before the generator produces another row.
            self.cur.execute.assert_called_once_with(
                b"one;two"
            )

            yield (b"three",)

        with patch.object(
            batch,
            "CLIENT_IMPORT_BATCH_MAX_ROWS",
            2,
        ):

            self.stage(records())

        self.assertEqual(
            self.cur.execute.call_args_list,
            [
                call(b"one;two"),
                call(b"three"),
            ],
        )

    def test_invalid_driver_serialization_rejected(self):

        for value in (
            None,
            "",
            b"",
            "not-bytes",
            bytearray(b"invalid"),
        ):

            with self.subTest(value_type=type(value)):

                self.cur.reset_mock()

                self.cur.mogrify.side_effect = (
                    lambda *args, result=value: result
                )

                with self.assertRaises(
                    batch.ClientImportBatchError
                ):

                    self.stage([(b"row",)])

                self.cur.execute.assert_not_called()

    def test_serialization_failure_stops_consumption(self):

        self.cur.mogrify.side_effect = [
            b"first",
            RuntimeError(
                "SYNTHETIC_SERIALIZATION_FAILURE"
            ),
        ]

        with self.assertRaises(RuntimeError):

            self.stage([
                (b"first",),
                (b"second",),
                (b"third",),
            ])

        self.assertEqual(
            self.cur.mogrify.call_count,
            2,
        )

        self.cur.execute.assert_not_called()

    def test_database_failure_stops_without_retry(self):

        self.cur.execute.side_effect = [
            None,
            RuntimeError(
                "SYNTHETIC_INSERTION_FAILURE"
            ),
        ]

        with patch.object(
            batch,
            "CLIENT_IMPORT_BATCH_MAX_ROWS",
            2,
        ):

            with self.assertRaises(RuntimeError):

                self.stage([
                    (b"one",),
                    (b"two",),
                    (b"three",),
                    (b"four",),
                    (b"five",),
                ])

        self.assertEqual(
            self.cur.execute.call_args_list,
            [
                call(b"one;two"),
                call(b"three;four"),
            ],
        )

        self.assertEqual(
            self.cur.mogrify.call_count,
            4,
        )

    def test_invalid_transaction_rejected(self):

        cases = [
            (self.conn, "closed", 1),
            (self.conn, "autocommit", True),
            (self.cur, "closed", True),
            (self.cur, "connection", MagicMock()),
        ]

        for target, name, value in cases:

            with self.subTest(attribute=name):

                with patch.object(
                    target, name, value
                ):

                    with self.assertRaises(
                        batch.ClientImportBatchError
                    ):

                        self.stage([(b"row",)])

                self.cur.mogrify.assert_not_called()
                self.cur.execute.assert_not_called()


if __name__ == "__main__":
    unittest.main()
