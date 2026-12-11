"""Bounded SQL staging for protected Client import rows."""

CLIENT_IMPORT_BATCH_MAX_ROWS = 100
CLIENT_IMPORT_BATCH_MAX_SQL_BYTES = 1024 * 1024


class ClientImportBatchError(Exception):
    """Safe protected Client batch preparation failure."""


def stage_encrypted_client_rows(
    conn,
    cur,
    statement,
    records,
):
    """Stage an iterable of already-encrypted row parameters.

    The statement must be an application-owned INSERT template.
    Values are serialized exclusively by the PostgreSQL driver.

    Ordinary batches have both row-count and serialized SQL byte
    limits. An individual statement exceeding the byte target is
    executed alone to preserve existing supported row semantics.

    The caller owns the transaction and reservation. This function
    never commits, rolls back, closes the connection, or retries
    a failed database operation.
    """

    if (
        conn.closed != 0
        or conn.autocommit is not False
        or cur.closed is not False
        or cur.connection is not conn
    ):
        raise ClientImportBatchError(
            "Protected Client batch transaction unavailable."
        )

    if (
        type(statement) is not str
        or not statement.strip()
    ):
        raise ClientImportBatchError(
            "Protected Client batch statement unavailable."
        )

    pending = []
    pending_bytes = 0

    def flush():
        nonlocal pending_bytes

        if not pending:
            return

        cur.execute(b";".join(pending))

        pending.clear()
        pending_bytes = 0

    for record in records:

        rendered = cur.mogrify(statement, record)

        if (
            type(rendered) is not bytes
            or not rendered
        ):
            raise ClientImportBatchError(
                "Protected Client batch preparation failed."
            )

        size = len(rendered)

        # Preserve valid individual rows exceeding the
        # ordinary batch target. Never combine them with
        # other records.
        if size > CLIENT_IMPORT_BATCH_MAX_SQL_BYTES:

            flush()

            cur.execute(rendered)

            continue

        additional_bytes = size + (
            1 if pending else 0
        )

        if (
            pending
            and pending_bytes + additional_bytes
                > CLIENT_IMPORT_BATCH_MAX_SQL_BYTES
        ):
            flush()

        if pending:
            pending_bytes += 1

        pending.append(rendered)
        pending_bytes += size

        if len(pending) >= CLIENT_IMPORT_BATCH_MAX_ROWS:
            flush()

    flush()
