"""Static APNs authorization schema contract tests.

No application imports, database connections, or credentials.
"""

import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class APNsAuthorizationSchemaTests(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.migration = (
            ROOT / "migrations/master_admin_apns_devices_v1.sql"
        ).read_text()

        cls.auth_schema = (
            ROOT / "migrations/master_admin_api_auth_v1.sql"
        ).read_text()

        cls.app_source = (ROOT / "app.py").read_text()

    def test_security_version_is_required(self):
        self.assertRegex(
            self.migration,
            r"registered_security_session_version "
            r"INTEGER NOT NULL\s+CHECK "
            r"\(registered_security_session_version >= 0\)",
        )

    def test_password_marker_is_nullable(self):
        self.assertIn(
            "registered_password_changed_at_marker VARCHAR(64),",
            self.migration,
        )
        self.assertNotIn(
            "registered_password_changed_at_marker "
            "VARCHAR(64) NOT NULL",
            self.migration,
        )

    def test_snapshot_matches_existing_session_types(self):
        self.assertIn(
            "security_session_version INTEGER NOT NULL",
            self.auth_schema,
        )
        self.assertIn(
            "password_changed_at_marker VARCHAR(64)",
            self.auth_schema,
        )

    def test_session_cleanup_does_not_delete_devices(self):
        self.assertRegex(
            self.migration,
            r"master_admin_api_session_id BIGINT\s+"
            r"REFERENCES master_admin_api_sessions\(\s*"
            r"master_admin_api_session_id\s*\)\s*"
            r"ON DELETE SET NULL",
        )

    def test_existing_account_security_rules_present(self):
        for marker in (
            'current_role == "master_admin"',
            "must_change_password",
            "current_security_version",
            "session_security_version",
            "session_password_marker",
            "password_changed_at.isoformat()",
        ):
            with self.subTest(marker=marker):
                self.assertIn(marker, self.app_source)

    def test_push_remains_disabled_by_default(self):
        self.assertIn(
            "push_enabled BOOLEAN NOT NULL DEFAULT FALSE",
            self.migration,
        )


if __name__ == "__main__":
    unittest.main()
