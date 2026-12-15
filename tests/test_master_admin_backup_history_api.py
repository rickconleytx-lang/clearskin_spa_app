import unittest

from functools import wraps
from unittest.mock import MagicMock, patch

from flask import Flask, abort, request

from services.master_admin_backup_history import (
    register_system_backup_history_api,
)


MODULE = "services.master_admin_backup_history"

URL = "/api/master-admin/system-backup-history"


class BackupHistoryAPITest(unittest.TestCase):

    def setUp(self):
        app = Flask(__name__)
        app.config["TESTING"] = True

        self.connection = MagicMock()

        def require_master_admin(function):
            @wraps(function)
            def protected(*args, **kwargs):
                if request.headers.get("Authorization") != (
                    "Bearer synthetic-admin"
                ):
                    abort(401)

                return function(*args, **kwargs)

            return protected

        register_system_backup_history_api(
            app,
            get_connection=lambda: self.connection,
            require_master_admin=require_master_admin,
        )

        self.client = app.test_client()

        self.headers = {
            "Authorization": "Bearer synthetic-admin"
        }

    def test_authorization_and_invalid_queries(self):
        self.assertEqual(
            self.client.get(URL).status_code,
            401,
        )

        for query in (
            "?kind=nightly",
            "?offset=-1",
            "?offset=100001",
            "?kind=manual&kind=reported",
            "?unexpected=yes",
        ):
            response = self.client.get(
                URL + query,
                headers=self.headers,
            )

            self.assertEqual(
                response.status_code,
                400,
            )

        self.connection.cursor.assert_not_called()

    def test_read_only_filtered_history(self):
        page = {
            "items": [],
            "kind": "manual",
            "limit": 50,
            "offset": 50,
            "has_more": False,
            "history_days": 365,
            "checked_at": "2026-12-13T23:30:00Z",
        }

        with patch(
            f"{MODULE}.read_system_backup_history",
            return_value=page,
        ) as read:
            response = self.client.get(
                URL + "?kind=manual&offset=50",
                headers=self.headers,
            )

        self.assertEqual(response.status_code, 200)

        self.assertEqual(
            response.get_json()["history"],
            page,
        )

        self.assertEqual(
            response.headers["Cache-Control"],
            "no-store",
        )

        self.assertEqual(
            read.call_args.kwargs,
            {
                "kind": "manual",
                "offset": 50,
                "limit": 50,
            },
        )

        self.connection.set_session.assert_called_once_with(
            readonly=True,
            autocommit=False,
        )

        self.connection.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
