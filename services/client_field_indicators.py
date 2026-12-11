"""Presentation-only encryption field indicators."""

from contextlib import suppress

from .client_field_readiness import (
    require_client_encryption_ready,
)

from .client_field_storage import (
    get_protected_health_columns,
)


def get_active_encrypted_health_fields(connect, environ):
    """Return field identities after readiness verification."""

    conn = None
    cur = None

    try:
        conn = connect()

        conn.set_session(
            readonly=True,
            autocommit=False,
        )

        cur = conn.cursor()

        cur.execute(
            "SET LOCAL statement_timeout = '3s'"
        )

        require_client_encryption_ready(
            cur, environ
        )

        return get_protected_health_columns()

    except Exception:
        # Never display an unverified encryption claim.
        return frozenset()

    finally:
        if cur is not None:
            with suppress(Exception):
                cur.close()

        if conn is not None:
            with suppress(Exception):
                conn.rollback()

            with suppress(Exception):
                conn.close()
