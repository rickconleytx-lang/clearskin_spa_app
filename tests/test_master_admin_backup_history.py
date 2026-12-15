import os
import unittest

from datetime import datetime, timedelta, timezone
from uuid import uuid4

import psycopg2

from services.master_admin_backup_history import (
    BackupHistoryError,
    read_system_backup_history,
)


SOCKET = os.environ.get("PSP_HISTORY_TEST_SOCKET")


@unittest.skipUnless(
    SOCKET,
    "Disposable history test database required.",
)
class BackupHistoryTest(unittest.TestCase):

    def setUp(self):
        self.conn = psycopg2.connect(
            host=SOCKET,
            port=55439,
            dbname="postgres",
            user="psp_history_test",
            sslmode="disable",
            connect_timeout=5,
        )

        self.cur = self.conn.cursor()

        self.now = datetime(
            2026, 12, 13, 23, 30,
            tzinfo=timezone.utc,
        )

        self.cur.execute(
            """
            INSERT INTO master_admin_backup_sources (
                source_key, enabled
            )
            VALUES ('synthetic_imac', TRUE)
            """
        )

        # Three periodic reports describing one successful run.
        self.nightly_start = (
            self.now - timedelta(hours=19)
        )

        for index in range(3):
            self.insert_report(
                self.nightly_start,
                reported_delay=10 + index * 5,
            )

        # One older, failed execution.
        self.insert_report(
            self.now - timedelta(days=2),
            status="failed",
        )

        # One execution outside the history window.
        self.insert_report(
            self.now - timedelta(days=366),
        )

        self.manual_id = self.insert_manual(
            source="web",
            requested=self.now - timedelta(hours=2),
            succeeded=True,
        )

        self.expired_id = self.insert_manual(
            source="swift",
            requested=self.now - timedelta(hours=1),
        )

        # Verify read-only expiration before persisting
        # the expired request's lifecycle transition.
        projected = read_system_backup_history(
            self.cur,
            kind="manual",
            now=self.now,
        )

        expired = next(
            item for item in projected["items"]
            if item["id"] == self.expired_id
        )

        self.assertEqual(expired["status"], "expired")

        self.cur.execute(
            '''
            SELECT status
            FROM master_admin_backup_requests
            WHERE id = %s
            ''',
            (self.expired_id.removeprefix("manual:"),),
        )

        self.assertEqual(
            self.cur.fetchone()[0],
            "pending",
        )

        # Complete the older request's lifecycle before
        # inserting another active manual backup request.
        self.cur.execute(
            '''
            UPDATE master_admin_backup_requests
               SET status = 'expired',
                   finished_at = expires_at,
                   failure_code = 'request_expired'
             WHERE id = %s
               AND status = 'pending'
            ''',
            (self.expired_id.removeprefix("manual:"),),
        )

        self.assertEqual(self.cur.rowcount, 1)

        self.pending_id = self.insert_manual(
            source="swift",
            requested=self.now - timedelta(minutes=1),
        )

    def tearDown(self):
        self.conn.rollback()
        self.cur.close()
        self.conn.close()

    def insert_report(
        self,
        started,
        *,
        status="success",
        reported_delay=10,
    ):
        finished = started + timedelta(minutes=4)

        reported = started + timedelta(
            minutes=reported_delay
        )

        success = status == "success"

        self.cur.execute(
            """
            INSERT INTO master_admin_backup_reports (
                source_key,
                report_uuid,
                reported_at,
                received_at,
                run_started_at,
                run_finished_at,
                last_success_at,
                run_status,
                icloud_status,
                peachvault_status,
                failure_code
            )
            VALUES (
                'synthetic_imac',
                %s, %s, %s, %s, %s,
                %s, %s, %s, %s, %s
            )
            """,
            (
                str(uuid4()),
                reported,
                reported,
                started,
                finished,
                finished if success else None,
                status,
                "success" if success else "failed",
                "success",
                None if success else "synthetic_failure",
            ),
        )

    def insert_manual(
        self,
        *,
        source,
        requested,
        succeeded=False,
    ):
        request_id = str(uuid4())

        self.cur.execute(
            """
            INSERT INTO master_admin_backup_requests (
                id,
                idempotency_key,
                requested_by,
                request_source,
                requested_at,
                expires_at,
                status,
                claimed_by,
                claimed_at,
                started_at,
                finished_at,
                icloud_status,
                peachvault_status
            )
            VALUES (
                %s, %s, '101', %s, %s,
                %s, %s, %s, %s, %s,
                %s, %s, %s
            )
            """,
            (
                request_id,
                str(uuid4()),
                source,
                requested,
                requested + timedelta(minutes=5),
                "succeeded" if succeeded else "pending",
                "synthetic-imac" if succeeded else None,
                requested + timedelta(seconds=10)
                    if succeeded else None,
                requested + timedelta(seconds=11)
                    if succeeded else None,
                requested + timedelta(minutes=4)
                    if succeeded else None,
                "success" if succeeded else "unknown",
                "success" if succeeded else "unknown",
            ),
        )

        return "manual:" + request_id

    def history(self, **kwargs):
        return read_system_backup_history(
            self.cur,
            now=self.now,
            **kwargs,
        )

    def test_combined_history_and_deduplication(self):
        result = self.history()

        items = result["items"]

        self.assertEqual(len(items), 5)

        self.assertEqual(
            [item["status"] for item in items],
            [
                "pending",
                "expired",
                "succeeded",
                "succeeded",
                "failed",
            ],
        )

        self.assertEqual(
            items[0]["id"],
            self.pending_id,
        )

        self.assertEqual(
            items[1]["id"],
            self.expired_id,
        )

        self.assertEqual(
            items[2]["id"],
            self.manual_id,
        )

        self.assertEqual(
            items[2]["request_source"],
            "web",
        )

        self.assertEqual(
            items[3]["kind"],
            "reported",
        )

        self.assertIsNone(
            items[3]["request_source"]
        )

        # Persisted expiration remains unchanged.
        self.cur.execute(
            """
            SELECT status
            FROM master_admin_backup_requests
            WHERE id = %s
            """,
            (self.expired_id.removeprefix("manual:"),),
        )

        self.assertEqual(
            self.cur.fetchone()[0],
            "expired",
        )

        # All five periodic report rows remain preserved.
        self.cur.execute(
            "SELECT COUNT(*) FROM master_admin_backup_reports"
        )

        self.assertEqual(
            self.cur.fetchone()[0],
            5,
        )

    def test_filters_pagination_and_validation(self):
        reported = self.history(kind="reported")

        self.assertEqual(len(reported["items"]), 2)

        manual = self.history(kind="manual")

        self.assertEqual(len(manual["items"]), 3)

        first = self.history(limit=2)

        second = self.history(
            limit=2,
            offset=2,
        )

        third = self.history(
            limit=2,
            offset=4,
        )

        self.assertTrue(first["has_more"])
        self.assertTrue(second["has_more"])
        self.assertFalse(third["has_more"])

        ids = [
            item["id"]
            for page in (first, second, third)
            for item in page["items"]
        ]

        self.assertEqual(len(ids), 5)
        self.assertEqual(len(set(ids)), 5)

        self.assertEqual(
            reported["history_days"],
            365,
        )

        for options in (
            {"kind": "nightly"},
            {"limit": 0},
            {"limit": 201},
            {"offset": -1},
        ):
            with self.assertRaises(BackupHistoryError):
                self.history(**options)


if __name__ == "__main__":
    unittest.main()
