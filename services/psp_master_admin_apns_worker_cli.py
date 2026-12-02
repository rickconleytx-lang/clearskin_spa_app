"""Manually invoked Master Admin APNs worker.

No Flask startup, dotenv loading, scheduling or implicit
database configuration.

Actual execution requires --execute and explicit activation.
Targeted test execution excludes general batch processing.
"""

import argparse
import json
import os
import re
import sys

from services.psp_master_admin_apns_environment import configured_apns_scope

from services.psp_master_admin_apns_worker import (
    MAX_BATCH_SIZE,
    apns_worker_enabled,
    run_apns_delivery_batch,
)


from services.psp_master_admin_apns_provider_config import (
    load_apns_provider_context,
)

from services.psp_master_admin_apns_submission import (
    submit_apns_delivery,
    targeted_test_enabled,
)


class APNsWorkerCLIError(RuntimeError):
    """Controlled worker entry point failure."""


def _connect(**kwargs):
    # Import PostgreSQL only when explicitly executing.
    import psycopg2

    return psycopg2.connect(**kwargs)


def _database_identifier(value):
    return (
        type(value) is str
        and re.fullmatch(
            r"[A-Za-z0-9_.-]{1,63}", value
        ) is not None
    )


def _absolute_path(value):
    return (
        type(value) is str
        and value.startswith("/")
        and len(value) <= 4096
        and "\\x00" not in value
        and "," not in value
        and os.path.normpath(value) == value
    )


def load_database_factory():
    """Require explicit local PostgreSQL connection settings.

    Verify the database name, role, server address, port
    and data directory on every new connection.

    Never use the application's default DATABASE_URL.
    """

    if configured_apns_scope() != ("local", "development"):
        raise APNsWorkerCLIError(
            "Local database factory requires Local/development"
        )

    # Prevent implicit libpq environment overrides,
    # including alternate services, hosts and options.
    if any(
        name.startswith("PG")
        for name in os.environ
    ):
        raise APNsWorkerCLIError(
            "Implicit PostgreSQL configuration prohibited"
        )

    host = os.environ.get(
        "PSP_APNS_WORKER_DB_HOST", ""
    )

    port_value = os.environ.get(
        "PSP_APNS_WORKER_DB_PORT", ""
    )

    database = os.environ.get(
        "PSP_APNS_WORKER_DB_NAME", ""
    )

    user = os.environ.get(
        "PSP_APNS_WORKER_DB_USER", ""
    )

    data_directory = os.environ.get(
        "PSP_APNS_WORKER_DB_DATA_DIRECTORY", ""
    )

    password = os.environ.get(
        "PSP_APNS_WORKER_DB_PASSWORD", ""
    )

    is_tcp = host == "127.0.0.1"

    if (
        not (is_tcp or _absolute_path(host))
        or not _absolute_path(data_directory)
        or not _database_identifier(database)
        or not _database_identifier(user)
        or database in (
            "postgres", "template0", "template1"
        )
        or re.fullmatch(
            r"[0-9]{1,5}", port_value
        ) is None
        or len(password) > 4096
    ):
        raise APNsWorkerCLIError(
            "Explicit local database configuration required"
        )

    port = int(port_value)

    if not 1 <= port <= 65535:
        raise APNsWorkerCLIError(
            "Invalid local database port"
        )

    settings = {
        "host": host,
        "port": port,
        "dbname": database,
        "user": user,
        "password": password,
        "passfile": "/dev/null",
        "connect_timeout": 5,
        "application_name": "psp_master_admin_apns_worker",
    }

    if is_tcp:
        settings["hostaddr"] = "127.0.0.1"

    expected = (
        database,
        user,
        data_directory,
        str(port),
        "127.0.0.1" if is_tcp else None,
    )

    def connection_factory():
        conn = None

        try:
            conn = _connect(**settings)

            if conn.autocommit is not False:
                raise APNsWorkerCLIError(
                    "Explicit database transaction required"
                )

            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT
                        pg_catalog.current_database(),
                        current_user,
                        pg_catalog.current_setting(
                            'data_directory'
                        ),
                        pg_catalog.current_setting('port'),
                        pg_catalog.host(
                            pg_catalog.inet_server_addr()
                        )
                    """
                )

                if cur.fetchone() != expected:
                    raise APNsWorkerCLIError(
                        "Database identity mismatch"
                    )

                cur.execute(
                    "SET statement_timeout = '5s'"
                )

                cur.execute(
                    "SET lock_timeout = '5s'"
                )

                cur.execute(
                    """
                    SET idle_in_transaction_session_timeout
                        = '60s'
                    """
                )

            conn.commit()

            return conn

        except Exception:
            if conn is not None:
                try:
                    conn.rollback()
                except Exception:
                    pass

                try:
                    conn.close()
                except Exception:
                    pass

            raise APNsWorkerCLIError(
                "Protected local database unavailable"
            ) from None

    return connection_factory



def load_production_database_factory():
    """Explicit Render private-network connection, no URL fallback."""
    if (
        configured_apns_scope() != ("live", "production")
        or os.environ.get("RENDER") != "true"
        or any(name.startswith("PG") for name in os.environ)
    ):
        raise APNsWorkerCLIError(
            "Explicit Render Production configuration required"
        )

    prefix = "PSP_APNS_WORKER_DB_"
    host = os.environ.get(prefix + "HOST", "")
    port = os.environ.get(prefix + "PORT", "")
    database = os.environ.get(prefix + "NAME", "")
    user = os.environ.get(prefix + "USER", "")
    expected_role = os.environ.get(prefix + "EXPECTED_ROLE", "")
    password = os.environ.get(prefix + "PASSWORD", "")

    # A Render internal database hostname, not a socket, IP address,
    # public URL, multi-host string or implicit application database.
    if (
        re.fullmatch(r"dpg-[a-z0-9]+(?:-[a-z0-9]+)*", host) is None
        or len(host) > 63
        or port != "5432"
        or database != "clearskin_spa"
        or not _database_identifier(user)
        or not _database_identifier(expected_role)
        or not 0 < len(password) <= 4096
        or "\x00" in password
        or os.environ.get(prefix + "DATA_DIRECTORY", "")
    ):
        raise APNsWorkerCLIError(
            "Invalid explicit Production database configuration"
        )

    settings = {
        "host": host,
        "port": 5432,
        "dbname": database,
        "user": user,
        "password": password,
        "passfile": "/dev/null",
        "connect_timeout": 5,
        "sslmode": "require",
        "gssencmode": "disable",
        "application_name": "psp_master_admin_apns_worker",
    }
    expected = (
        database, user, expected_role, "5432", True, False
    )

    def connection_factory():
        conn = None
        try:
            if (
                configured_apns_scope() != ("live", "production")
                or os.environ.get("RENDER") != "true"
                or any(name.startswith("PG") for name in os.environ)
            ):
                raise APNsWorkerCLIError("Production scope unavailable")

            conn = _connect(**settings)
            if (
                conn.autocommit is not False
                or conn.info.ssl_in_use is not True
            ):
                raise APNsWorkerCLIError("Protected connection required")

            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT pg_catalog.current_database(),
                           session_user, current_user,
                           pg_catalog.current_setting('port'),
                           pg_catalog.inet_server_addr() IS NOT NULL,
                           pg_catalog.pg_is_in_recovery()
                    """
                )
                if cur.fetchone() != expected:
                    raise APNsWorkerCLIError("Database identity mismatch")

                cur.execute("SET search_path = pg_catalog, public")
                cur.execute("SET statement_timeout = '5s'")
                cur.execute("SET lock_timeout = '5s'")
                cur.execute(
                    "SET idle_in_transaction_session_timeout = '60s'"
                )

            conn.commit()
            return conn
        except Exception:
            if conn is not None:
                try:
                    conn.rollback()
                except Exception:
                    pass
                try:
                    conn.close()
                except Exception:
                    pass
            raise APNsWorkerCLIError(
                "Protected Production database unavailable"
            ) from None

    return connection_factory


def _execute_targeted_test(args):
    """Execute one explicitly identified dedicated test delivery."""

    scope = configured_apns_scope()

    if scope is None or not targeted_test_enabled():
        print(
            "STOP: Targeted APNs test execution is disabled",
            file=sys.stderr,
        )
        return 2

    try:
        if scope == ("live", "production"):
            factory = load_production_database_factory()

        elif scope == ("local", "development"):
            factory = load_database_factory()

        else:
            raise APNsWorkerCLIError("Invalid targeted scope")

        if (
            not targeted_test_enabled()
            or configured_apns_scope() != scope
        ):
            raise APNsWorkerCLIError(
                "Targeted execution authorization withdrawn"
            )

        provider = load_apns_provider_context()

        if provider is None:
            raise APNsWorkerCLIError(
                "Protected provider unavailable"
            )

        with provider:
            if (
                not targeted_test_enabled()
                or configured_apns_scope() != scope
            ):
                raise APNsWorkerCLIError(
                    "Targeted execution authorization withdrawn"
                )

            result = submit_apns_delivery(
                connection_factory=factory,
                provider=provider,
                delivery_id=args.test_delivery_id,
                test_target=(
                    args.test_owner_id,
                    args.test_notification_id,
                    args.test_device_id,
                ),
            )

        if not isinstance(result, dict):
            raise APNsWorkerCLIError(
                "Invalid targeted submission outcome"
            )

        status = result.get("status")
        submitted = result.get("submitted")

        if (
            type(status) is not str
            or type(submitted) is not bool
            or status not in {
                "accepted",
                "rejected",
                "uncertain",
                "skipped",
                "disabled",
                "not_found",
                "not_pending",
            }
            or (
                status in {"accepted", "rejected"}
                and not submitted
            )
            or (
                status in {
                    "skipped", "disabled",
                    "not_found", "not_pending",
                }
                and submitted
            )
        ):
            raise APNsWorkerCLIError(
                "Invalid targeted submission outcome"
            )

        # Emit only a fixed, sanitized result structure.
        print(json.dumps({
            "mode": "targeted_test",
            "status": status,
            "submitted": submitted,
        }, sort_keys=True))

        if status == "accepted":
            return 0

        if status in {"rejected", "uncertain"}:
            return 3

        return 2

    except Exception:
        print(
            "STOP: Controlled targeted APNs test failed",
            file=sys.stderr,
        )
        return 2


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=(
            "Controlled Master Admin APNs worker"
        ),
        allow_abbrev=False,
    )

    parser.add_argument(
        "--execute",
        action="store_true",
        help="Explicitly authorize one batch or targeted test",
    )

    parser.add_argument(
        "--batch-size",
        type=int,
        default=None,
        metavar="N",
        help="Maximum deliveries to process (1-20)",
    )

    parser.add_argument(
        "--test-delivery-id",
        type=int,
        metavar="ID",
    )

    parser.add_argument(
        "--test-notification-id",
        type=int,
        metavar="ID",
    )

    parser.add_argument(
        "--test-owner-id",
        type=int,
        metavar="ID",
    )

    parser.add_argument(
        "--test-device-id",
        type=int,
        metavar="ID",
    )

    args = parser.parse_args(argv)

    target_values = (
        args.test_delivery_id,
        args.test_notification_id,
        args.test_owner_id,
        args.test_device_id,
    )

    targeted = any(
        value is not None
        for value in target_values
    )

    if targeted:
        if (
            args.batch_size is not None
            or any(value is None for value in target_values)
            or not all(
                type(value) is int
                and 0 < value <= 9223372036854775807
                for value in target_values
            )
            or args.test_owner_id > 2147483647
        ):
            parser.error(
                "Targeted execution requires four valid "
                "identifiers and prohibits --batch-size"
            )

        if not args.execute:
            print(json.dumps({
                "status": "not_executed",
                "mode": "targeted_test",
            }, sort_keys=True))
            return 0

        return _execute_targeted_test(args)

    if args.batch_size is None:
        args.batch_size = 1

    if not 1 <= args.batch_size <= MAX_BATCH_SIZE:
        parser.error("Batch size must be between 1 and 20")

    if not args.execute:
        print(
            json.dumps({
                "status": "not_executed",
                "batch_size": args.batch_size,
            })
        )

        return 0

    if not apns_worker_enabled():
        print(
            "STOP: APNs worker is disabled",
            file=sys.stderr,
        )

        return 2

    try:
        if configured_apns_scope() == ("live", "production"):
            factory = load_production_database_factory()
        else:
            factory = load_database_factory()

        result = run_apns_delivery_batch(
            connection_factory=factory,
            batch_size=args.batch_size,
        )

        print(json.dumps(result, sort_keys=True))

        if result["status"] == "complete":
            return 0

        if result["status"] == "stopped":
            return 3

        return 2

    except Exception:
        print(
            "STOP: Controlled APNs worker failed",
            file=sys.stderr,
        )

        return 2


if __name__ == "__main__":
    raise SystemExit(main())
