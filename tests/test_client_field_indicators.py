"""Regression coverage for encryption field indicators."""

import unittest

from pathlib import Path
from unittest.mock import MagicMock, patch

from jinja2 import Environment, FileSystemLoader

from services.client_field_indicators import (
    get_active_encrypted_health_fields,
)


class ClientFieldIndicatorTests(unittest.TestCase):

    def setUp(self):
        self.conn = MagicMock()
        self.connect = MagicMock(return_value=self.conn)
        self.cur = self.conn.cursor.return_value
        self.environ = {}

        self.readiness = patch(
            "services.client_field_indicators."
            "require_client_encryption_ready"
        )

        self.ready = self.readiness.start()
        self.addCleanup(self.readiness.stop)

    def fields(self):
        return get_active_encrypted_health_fields(
            self.connect,
            self.environ,
        )

    def macros(self):
        root = Path(__file__).resolve().parents[1]

        env = Environment(
            loader=FileSystemLoader(root / "templates"),
            autoescape=True,
        )

        return env.get_template(
            "client_field_indicators.html"
        ).module

    def test_active_registry_fields(self):
        self.assertEqual(
            self.fields(),
            frozenset({"allergies", "medications"}),
        )

        self.ready.assert_called_once_with(
            self.cur, self.environ
        )

        self.conn.set_session.assert_called_once_with(
            readonly=True,
            autocommit=False,
        )

        self.conn.commit.assert_not_called()
        self.conn.rollback.assert_called_once()
        self.conn.close.assert_called_once()
        self.cur.close.assert_called_once()

    def test_unavailable_readiness_hides_indicators(self):
        self.ready.side_effect = RuntimeError(
            "Synthetic readiness failure."
        )

        self.assertEqual(self.fields(), frozenset())

        self.conn.commit.assert_not_called()
        self.conn.rollback.assert_called_once()
        self.conn.close.assert_called_once()

    def test_unavailable_connection_hides_indicators(self):
        self.connect.side_effect = RuntimeError(
            "Synthetic connection failure."
        )

        self.assertEqual(self.fields(), frozenset())
        self.ready.assert_not_called()

    def test_lock_markup_and_tooltip(self):
        macro = self.macros().encrypted_field_lock
        fields = self.fields()

        for field in ("allergies", "medications"):
            result = macro(field, fields)

            self.assertIn(
                "psp-encrypted-field-lock",
                result,
            )

            self.assertIn(
                'title="This field is encrypted at rest."',
                result,
            )

        for field in ("skin_conditions", "notes_one"):
            self.assertNotIn(
                "psp-encrypted-field-lock",
                macro(field, fields),
            )

        self.assertNotIn(
            "psp-encrypted-field-lock",
            macro("allergies", frozenset()),
        )

    def test_shared_legend_visibility(self):
        legend = self.macros().encrypted_field_legend

        self.assertIn(
            "&#128274; indicates encrypted fields",
            legend(self.fields()),
        )

        self.assertEqual(
            legend(frozenset()).strip(),
            "",
        )


if __name__ == "__main__":
    unittest.main()
