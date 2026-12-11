"""Permanent tests for the controlled Client conversion utility."""

import base64
import json
import secrets
import unittest
from unittest.mock import MagicMock, patch

import psycopg2

from psycopg2.extensions import (
    TRANSACTION_STATUS_IDLE,
    TRANSACTION_STATUS_INTRANS,
)

from services.client_field_runtime import (
    load_client_field_runtime_config,
)

from services import client_field_conversion as conversion


class ClientFieldConversionTests(unittest.TestCase):

    def setUp(self):
        self.config = load_client_field_runtime_config({
            "PSP_CLIENT_FIELD_ENCRYPTION_KEYS": json.dumps({
                "synthetic1": base64.urlsafe_b64encode(
                    secrets.token_bytes(32)
                ).decode("ascii")
            }),
            "PSP_CLIENT_FIELD_ENCRYPTION_ACTIVE_KEY_ID":
                "synthetic1"
        })

        self.conn = MagicMock()
        self.conn.closed = 0
        self.conn.autocommit = False
        self.conn.get_transaction_status.return_value = (
            TRANSACTION_STATUS_IDLE
        )

        self.cur = self.conn.cursor.return_value.__enter__.return_value
        self.cur.rowcount = 1

        self.original = (
            71, 101, 901, 0,
            "Synthetic allergy", "",
            b"unchanged health fingerprint"
        )

        self.reads = 0
        self.alter = lambda row: row

        self.patch("_configure_transaction")
        self.patch("_verify_prepared")

        self.inventory = self.patch("_inventory")
        self.inventory.return_value = (1, 4, 4, 0, 0, 0, 0)

        self.controls = self.patch("_control_snapshot")
        self.controls.return_value = (
            ((11, b"run fingerprint"),),
            ((12, b"row fingerprint"),)
        )

        self.health = self.patch("_health_rows")
        self.health.side_effect = self.read_health

    def patch(self, name):
        patcher = patch.object(conversion, name)
        value = patcher.start()
        self.addCleanup(patcher.stop)
        return value

    def read_health(self, cur, columns):
        self.reads += 1

        if self.reads == 1:
            return [self.original]

        parameters = cur.execute.call_args.args[1]

        row = (
            *self.original[:3],
            1,
            *parameters[:2],
            self.original[-1]
        )

        return [self.alter(row)]

    def execute(self, **overrides):
        options = {
            "expected_health_profiles": 1,
            "expected_import_runs": 4,
            "expected_import_rows": 4,
        }

        options.update(overrides)

        return conversion.convert_legacy_client_health(
            self.conn, self.config, **options
        )

    def test_default_verified_rollback(self):
        result = self.execute()

        self.assertEqual(result, {
            "health_profiles_verified": 1,
            "protected_field_slots_verified": 2,
            "import_runs_preserved": 4,
            "import_rows_preserved": 4,
            "committed": False,
        })

        self.conn.rollback.assert_called_once()
        self.conn.commit.assert_not_called()

    def test_explicit_commit(self):
        result = self.execute(commit=True)

        self.assertTrue(result["committed"])
        self.conn.commit.assert_called_once()
        self.conn.rollback.assert_not_called()

    def test_inventory_mismatch_and_client_records(self):
        self.inventory.return_value = (1, 4, 4, 1, 0, 0, 0)

        with self.assertRaisesRegex(
            conversion.ClientFieldConversionError,
            "inventory"
        ):
            self.execute(commit=True)

        self.conn.commit.assert_not_called()
        self.conn.rollback.assert_called_once()
        self.cur.execute.assert_not_called()

    def test_invalid_approved_count(self):
        with self.assertRaises(
            conversion.ClientFieldConversionError
        ):
            self.execute(expected_health_profiles=True)

        self.conn.cursor.assert_not_called()
        self.conn.commit.assert_not_called()

    def test_existing_transaction_rejected(self):
        self.conn.get_transaction_status.return_value = (
            TRANSACTION_STATUS_INTRANS
        )

        with self.assertRaisesRegex(
            conversion.ClientFieldConversionError,
            "idle"
        ):
            self.execute()

        self.conn.cursor.assert_not_called()
        self.conn.rollback.assert_not_called()

    def test_registry_scope_change_rejected(self):
        with patch.object(
            conversion,
            "get_protected_health_columns",
            return_value=frozenset({
                "allergies", "medications", "notes1"
            })
        ):
            with self.assertRaisesRegex(
                conversion.ClientFieldConversionError,
                "scope review"
            ):
                self.execute()

        self.conn.cursor.assert_not_called()

    def test_nonlegacy_state_rejected(self):
        self.original = (
            *self.original[:3],
            1,
            *self.original[4:]
        )

        with self.assertRaisesRegex(
            conversion.ClientFieldConversionError,
            "legacy storage state"
        ):
            self.execute(commit=True)

        self.conn.commit.assert_not_called()
        self.conn.rollback.assert_called_once()

    def test_unrelated_import_change_rejected(self):
        self.controls.side_effect = [
            ((11, b"original"),),
            ((11, b"changed"),)
        ]

        with self.assertRaisesRegex(
            conversion.ClientFieldConversionError,
            "Unrelated import"
        ):
            self.execute(commit=True)

        self.conn.commit.assert_not_called()
        self.conn.rollback.assert_called_once()

    def test_unrelated_health_change_rejected(self):
        self.alter = lambda row: (
            *row[:-1], b"changed health fingerprint"
        )

        with self.assertRaisesRegex(
            conversion.ClientFieldConversionError,
            "Unrelated health"
        ):
            self.execute(commit=True)

        self.conn.commit.assert_not_called()
        self.conn.rollback.assert_called_once()

    def test_authentication_failure_rolls_back(self):
        self.alter = lambda row: (
            *row[:4], "invalid ciphertext", *row[5:]
        )

        with self.assertRaisesRegex(
            conversion.ClientFieldConversionError,
            "transaction rolled back"
        ):
            self.execute(commit=True)

        self.conn.commit.assert_not_called()
        self.conn.rollback.assert_called_once()

    def test_update_count_mismatch(self):
        self.cur.rowcount = 0

        with self.assertRaisesRegex(
            conversion.ClientFieldConversionError,
            "update count mismatch"
        ):
            self.execute(commit=True)

        self.conn.commit.assert_not_called()
        self.conn.rollback.assert_called_once()

    def test_uncertain_commit_not_retried(self):
        self.conn.commit.side_effect = (
            psycopg2.OperationalError("Synthetic failure")
        )

        with self.assertRaisesRegex(
            conversion.ClientFieldConversionError,
            "Commit outcome uncertain"
        ):
            self.execute(commit=True)

        self.conn.commit.assert_called_once()
        self.conn.rollback.assert_called_once()


if __name__ == "__main__":
    unittest.main()
