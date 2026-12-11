"""Transaction-owned admission for protected Client imports."""

# Reserved PSP Client import advisory lock identifier.
#
# The two-integer PostgreSQL advisory lock key space
# is separate from the single-bigint key space.
#
# Both values are fixed platform identifiers, not tenant,
# workspace, user, filename, or uploaded-data identifiers.
#
# All protected Client import creation paths must use
# this same key within the shared Production database.

CLIENT_IMPORT_LOCK_NAMESPACE = -1347637331
CLIENT_IMPORT_LOCK_RESOURCE = 1129074254

CLIENT_IMPORT_BUSY_MESSAGE = (
    "Another Client import is currently being processed. "
    "Please wait a moment and try again."
)

CLIENT_IMPORT_UNAVAILABLE_MESSAGE = (
    "Client import processing is temporarily unavailable. "
    "Please try again."
)


class ClientImportAdmissionError(Exception):
    """Safe Client import reservation failure."""


class ClientImportBusyError(ClientImportAdmissionError):
    """Another transaction owns the import reservation."""


def acquire_client_import_reservation(conn, cur):
    """Acquire a nonblocking transaction-owned reservation.

    The caller must retain this exact connection and
    transaction throughout protected import creation.

    This function never commits, rolls back, closes the
    connection, or explicitly releases the reservation.

    Transaction-local timeout limits are applied before
    reservation acquisition. Existing stricter positive
    timeout settings are preserved.

    PostgreSQL releases transaction-level advisory locks
    when the owning transaction ends.
    """

    try:
        if (
            conn.closed != 0
            or conn.autocommit is not False
            or cur.closed is not False
            or cur.connection is not conn
        ):
            raise ClientImportAdmissionError(
                CLIENT_IMPORT_UNAVAILABLE_MESSAGE
            )

        cur.execute(
            """
            SELECT set_config(
                policy.name,
                LEAST(
                    COALESCE(
                        NULLIF(settings.setting::integer, 0),
                        policy.limit_ms
                    ),
                    policy.limit_ms
                )::text || 'ms',
                true
            )
            FROM (
                VALUES
                    ('lock_timeout', 5000),
                    ('statement_timeout', 30000),
                    ('idle_in_transaction_session_timeout', 90000),
                    ('transaction_timeout', 120000)
            ) AS policy(name, limit_ms)
            LEFT JOIN pg_catalog.pg_settings AS settings
                ON settings.name = policy.name
                AND settings.unit = 'ms';

            SELECT pg_try_advisory_xact_lock(
                %s::integer,
                %s::integer
            )
            """,
            (
                CLIENT_IMPORT_LOCK_NAMESPACE,
                CLIENT_IMPORT_LOCK_RESOURCE,
            ),
        )

        result = cur.fetchone()

    except Exception:
        raise ClientImportAdmissionError(
            CLIENT_IMPORT_UNAVAILABLE_MESSAGE
        ) from None

    if (
        type(result) is not tuple
        or len(result) != 1
        or type(result[0]) is not bool
    ):
        raise ClientImportAdmissionError(
            CLIENT_IMPORT_UNAVAILABLE_MESSAGE
        )

    if result[0] is False:
        raise ClientImportBusyError(
            CLIENT_IMPORT_BUSY_MESSAGE
        )
