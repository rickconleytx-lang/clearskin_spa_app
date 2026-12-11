import ast
import unittest

from pathlib import Path
from unittest.mock import MagicMock


ROOT = Path(__file__).resolve().parents[1]


class SyntheticImportError(Exception):
    pass


class NonClientMutationBoundaryTests(unittest.TestCase):

    def setUp(self):

        self.conn = MagicMock()
        self.conn.autocommit = False

        self.cur = self.conn.cursor.return_value

        self.scope = {
            "spa_id": 101,
            "business_unit_id": 401,
            "import_run_id": 301,
        }

        self.connection_factory = MagicMock(
            return_value=self.conn
        )

        self.namespace = {
            "ImportServiceError": SyntheticImportError,
            "get_db_connection": self.connection_factory,
            "APPOINTMENT_IMPORT_PACKET_SIZE": 50,
            "APPOINTMENT_IMPORT_PACKET_MAX_ROWS": 50,
            "INCOME_IMPORT_PACKET_SIZE": 50,
            "INCOME_IMPORT_PACKET_MAX_ROWS": 50,
            "PEACHPOS_INCOME_IMPORT_PACKET_SIZE": 50,
            "PEACHPOS_INCOME_IMPORT_PACKET_MAX_ROWS": 50,
        }

        targets = {
            "update_financial_import_review_decision",
            "update_appointment_import_review_decision",
            "process_appointment_import_packet",
            "process_expense_import_packet",
            "process_income_import_packet",
            "process_peachpos_income_import_packet",
        }

        path = ROOT / "services/import_service.py"

        selected = [
            node
            for node in ast.parse(path.read_text()).body
            if isinstance(node, ast.FunctionDef)
            and node.name in targets
        ]

        self.assertEqual(
            {node.name for node in selected},
            targets,
        )

        exec(
            compile(
                ast.Module(
                    body=selected,
                    type_ignores=[],
                ),
                str(path),
                "exec",
            ),
            self.namespace,
        )

    def assert_client_run_rejected(
        self,
        function_name,
        expected_error,
        extra_columns=(),
        **arguments,
    ):

        for status in (
            "mapping",
            "review",
            "ready",
            "importing",
            "completed",
            "failed",
            "cancelled",
        ):

            with self.subTest(
                function=function_name,
                run_status=status,
            ):

                self.conn.reset_mock()
                self.connection_factory.reset_mock()

                self.cur.fetchone.return_value = (
                    "clients",
                    status,
                    *extra_columns,
                )

                def enforce_read_only(statement, parameters):

                    normalized = " ".join(
                        statement.upper().split()
                    )

                    self.assertTrue(
                        normalized.startswith("SELECT "),
                        "Unexpected mutation attempted.",
                    )

                    self.assertIn(
                        "FROM IMPORT_RUNS",
                        normalized,
                    )

                    self.assertNotIn(
                        "IMPORT_RUN_ROWS",
                        normalized,
                    )

                    self.assertIn(
                        "WHERE IMPORT_RUN_ID = %S",
                        normalized,
                    )

                    self.assertIn(
                        "AND SPA_ID = %S",
                        normalized,
                    )

                    self.assertIn(
                        "AND BUSINESS_UNIT_ID = %S",
                        normalized,
                    )

                    self.assertIn(
                        "FOR UPDATE",
                        normalized,
                    )

                    self.assertEqual(
                        parameters,
                        (301, 101, 401),
                    )

                self.cur.execute.side_effect = (
                    enforce_read_only
                )

                with self.assertRaises(
                    SyntheticImportError
                ) as captured:

                    self.namespace[function_name](
                        **self.scope,
                        **arguments,
                    )

                self.assertIn(
                    expected_error.lower(),
                    str(captured.exception).lower(),
                )

                self.connection_factory.assert_called_once()

                self.cur.execute.assert_called_once()
                self.cur.fetchone.assert_called_once()
                self.cur.fetchall.assert_not_called()
                self.cur.executemany.assert_not_called()

                self.conn.commit.assert_not_called()

                self.cur.close.assert_called_once()
                self.conn.close.assert_called_once()

    def test_financial_review_rejects_client_runs(self):

        self.assert_client_run_rejected(
            "update_financial_import_review_decision",
            "financial imports only",
            import_run_row_id=501,
            decision="approved",
        )

    def test_appointment_review_rejects_client_runs(self):

        self.assert_client_run_rejected(
            "update_appointment_import_review_decision",
            "Appointment imports only",
            import_run_row_id=501,
            decision="approved",
            reviewed_by_user_id=901,
        )

    def test_appointment_packet_rejects_client_runs(self):

        self.assert_client_run_rejected(
            "process_appointment_import_packet",
            "Appointment runs only",
            extra_columns=(901,),
            packet_size=1,
        )

    def test_expense_packet_rejects_client_runs(self):

        self.assert_client_run_rejected(
            "process_expense_import_packet",
            "Expense imports only",
            packet_size=1,
        )

    def test_income_packet_rejects_client_runs(self):

        self.assert_client_run_rejected(
            "process_income_import_packet",
            "standard Income runs only",
            packet_size=1,
        )

    def test_peachpos_packet_rejects_client_runs(self):

        self.assert_client_run_rejected(
            "process_peachpos_income_import_packet",
            "PeachPOS Income runs only",
            extra_columns=({},),
            packet_size=1,
        )


if __name__ == "__main__":
    unittest.main()
