import ast
import unittest
from pathlib import Path
from types import SimpleNamespace

from services.psp_master_admin_apns_registration import (
    APNsRegistrationError,
    revoke_session_devices_if_table_exists,
)


class FakeCursor:
    def __init__(self, table_exists=True, session_exists=True,
                 fail_revoke=False):
        self.table_exists = table_exists
        self.session_exists = session_exists
        self.fail_revoke = fail_revoke
        self.timeline = []
        self.last = None
        self.closed = False

    def execute(self, sql, params=None):
        if "UPDATE master_admin_api_sessions" in sql:
            self.last = "session"
        elif "to_regclass" in sql:
            self.last = "probe"
        elif "UPDATE master_admin_apns_devices" in sql:
            self.last = "revoke"
            if self.fail_revoke:
                raise RuntimeError("simulated database failure")
        else:
            raise AssertionError("Unexpected SQL in logout test")

        self.timeline.append((self.last, params))

    def fetchone(self):
        if self.last == "session":
            return (20,) if self.session_exists else None
        if self.last == "probe":
            return (
                ("master_admin_apns_devices",)
                if self.table_exists else (None,)
            )
        raise AssertionError("Unexpected fetchone")

    def fetchall(self):
        if self.last != "revoke":
            raise AssertionError("Unexpected fetchall")
        return [(101,)]

    def close(self):
        self.closed = True


class FakeConnection:
    def __init__(self, cursor):
        self.cursor_obj = cursor
        self.autocommit = True
        self.commits = 0
        self.rollbacks = 0
        self.closed = False

    def cursor(self):
        return self.cursor_obj

    def commit(self):
        self.cursor_obj.timeline.append(("commit", None))
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1

    def close(self):
        self.closed = True


def actual_logout_handler(connection):
    """Execute just the actual logout function, not app.py startup."""
    tree = ast.parse(Path("app.py").read_text())
    functions = [
        node for node in tree.body
        if isinstance(node, ast.FunctionDef)
        and node.name == "master_admin_api_logout"
    ]
    if len(functions) != 1:
        raise AssertionError("Logout function missing")

    fn = functions[0]
    fn.decorator_list = []
    module = ast.fix_missing_locations(
        ast.Module(body=[fn], type_ignores=[])
    )

    namespace = {
        "g": SimpleNamespace(master_admin_api={
            "master_admin_user_id": 10,
            "master_admin_api_session_id": 20,
        }),
        "get_db_connection": lambda: connection,
        "jsonify": lambda payload: payload,
        "_mfa_no_store": lambda response: response,
        "log_security": lambda *args, **kwargs: None,
        "app": SimpleNamespace(
            logger=SimpleNamespace(
                exception=lambda *args, **kwargs: None
            )
        ),
    }

    exec(compile(module, "app.py", "exec"), namespace)
    return namespace["master_admin_api_logout"]


class APNsLogoutTests(unittest.TestCase):
    def test_missing_migration_does_not_break_logout(self):
        cur = FakeCursor(table_exists=False)
        conn = FakeConnection(cur)
        response = actual_logout_handler(conn)()
        self.assertTrue(response["success"])
        self.assertEqual(conn.commits, 1)
        self.assertEqual(conn.rollbacks, 0)
        self.assertEqual(
            [item[0] for item in cur.timeline],
            ["session", "probe", "commit"],
        )
        self.assertTrue(conn.closed)
        self.assertTrue(cur.closed)

    def test_device_revoke_happens_before_commit(self):
        cur = FakeCursor(table_exists=True)
        conn = FakeConnection(cur)
        response = actual_logout_handler(conn)()
        self.assertTrue(response["success"])
        self.assertEqual(
            [item[0] for item in cur.timeline],
            ["session", "probe", "revoke", "commit"],
        )
        self.assertEqual(cur.timeline[2][1], (10, 20))
        self.assertEqual(conn.commits, 1)

    def test_already_revoked_session_skips_device_change(self):
        cur = FakeCursor(session_exists=False)
        conn = FakeConnection(cur)
        response = actual_logout_handler(conn)()
        self.assertEqual(response[1], 401)
        self.assertEqual(
            [item[0] for item in cur.timeline],
            ["session"],
        )
        self.assertEqual(conn.commits, 0)
        self.assertGreaterEqual(conn.rollbacks, 1)

    def test_device_revoke_failure_rolls_back_logout(self):
        cur = FakeCursor(fail_revoke=True)
        conn = FakeConnection(cur)
        actual_logout_handler(conn)()
        self.assertEqual(conn.commits, 0)
        self.assertGreaterEqual(conn.rollbacks, 1)
        self.assertTrue(conn.closed)
        self.assertTrue(cur.closed)

    def test_invalid_context_never_probes_database(self):
        cur = FakeCursor()
        with self.assertRaises(APNsRegistrationError):
            revoke_session_devices_if_table_exists(
                cur=cur, user_id=0, session_id=20
            )
        self.assertEqual(cur.timeline, [])


if __name__ == "__main__":
    unittest.main()
