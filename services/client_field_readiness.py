"""Database readiness verification for protected client operations.

The caller supplies its existing database cursor and environment.
The caller remains responsible for authorization, transactions,
record authentication and rollback after database errors.

This module does not open connections, activate encryption,
modify database records or commit transactions.
"""

from .client_field_crypto import ClientFieldCryptoError

from .client_field_runtime import (
    load_client_field_runtime_config,
)


_READINESS_SQL = """
SELECT
    COALESCE(
        (
SELECT
    pg_catalog.to_regclass('client_health_profile')
        = pg_catalog.to_regclass('public.client_health_profile')

    AND pg_catalog.to_regclass('import_runs')
        = pg_catalog.to_regclass('public.import_runs')

    AND pg_catalog.to_regclass('import_run_rows')
        = pg_catalog.to_regclass('public.import_run_rows')

    AND pg_catalog.current_setting('session_replication_role')
        IN ('origin', 'local')

    AND NOT EXISTS (
        SELECT 1
        FROM (
            VALUES
                (
                    'public.client_health_profile',
                    'chk_client_field_storage_state'
                ),
                (
                    'public.client_health_profile',
                    'chk_client_field_storage_format'
                ),
                (
                    'public.client_health_profile',
                    'chk_client_field_encryption_active'
                ),
                (
                    'public.import_run_rows',
                    'chk_client_import_storage_state'
                ),
                (
                    'public.import_run_rows',
                    'chk_client_import_storage_format'
                )
        ) AS expected(relation_name, constraint_name)

        WHERE NOT EXISTS (
            SELECT 1
            FROM pg_catalog.pg_constraint c

            WHERE c.conrelid =
                pg_catalog.to_regclass(expected.relation_name)

              AND c.conname = expected.constraint_name
              AND c.contype = 'c'
              AND c.convalidated
              AND c.conenforced
        )
    )

    AND NOT EXISTS (
        SELECT 1
        FROM (
            VALUES
                (
                    'public.client_health_profile',
                    'trg_psp_encrypted_health_identity'
                ),
                (
                    'public.import_runs',
                    'trg_psp_client_import_run_identity'
                ),
                (
                    'public.import_run_rows',
                    'trg_psp_client_import_storage'
                )
        ) AS expected(relation_name, trigger_name)

        WHERE NOT EXISTS (
            SELECT 1
            FROM pg_catalog.pg_trigger t

            WHERE t.tgrelid =
                pg_catalog.to_regclass(expected.relation_name)

              AND t.tgname = expected.trigger_name
              AND t.tgenabled IN ('O', 'A')
              AND NOT t.tgisinternal
        )
    )
        ),
        FALSE
    )
    AND NOT EXISTS (
        SELECT 1
        FROM (
            VALUES
('public.import_runs'::regclass, 'chk_client_import_run_metadata_state'),
('public.import_runs'::regclass, 'chk_client_import_run_metadata_format'),
('public.import_runs'::regclass, 'chk_client_import_run_metadata_active'),
('public.import_run_rows'::regclass, 'chk_client_import_row_metadata_state'),
('public.import_run_rows'::regclass, 'chk_client_import_row_metadata_format'),
('public.import_run_rows'::regclass, 'chk_client_import_row_metadata_active')
        ) AS required(relation_id, constraint_name)
        WHERE NOT EXISTS (
            SELECT 1
            FROM pg_catalog.pg_constraint c
            WHERE c.conrelid = required.relation_id
              AND c.conname = required.constraint_name
              AND c.contype = 'c'
              AND c.convalidated
              AND c.conenforced
        )
    )
"""




# Client Import optimistic concurrency must be available
# before protected storage operations are permitted.

_READINESS_SQL = (
    "SELECT COALESCE(("
    + _READINESS_SQL.strip().rstrip(";")
    + "), FALSE) AND "
    + """
    EXISTS (
        SELECT 1
        FROM pg_catalog.pg_attribute AS a
        WHERE a.attrelid = 'public.import_runs'::regclass
          AND a.attname = 'client_import_revision'
          AND a.atttypid = 'pg_catalog.int8'::regtype
          AND a.attnum > 0
          AND a.attnotnull
          AND NOT a.attisdropped
    )
    AND EXISTS (
        SELECT 1
        FROM pg_catalog.pg_constraint AS c
        WHERE c.conrelid = 'public.import_runs'::regclass
          AND c.conname = 'chk_client_import_revision_positive'
          AND c.contype = 'c'
          AND c.convalidated
          AND c.conenforced
    )
    AND EXISTS (
        SELECT 1
        FROM pg_catalog.pg_trigger AS t
        WHERE t.tgrelid = 'public.import_runs'::regclass
          AND t.tgname = 'trg_psp_client_import_revision'
          AND t.tgenabled IN ('O', 'A')
          AND NOT t.tgisinternal
          AND t.tgtype = 19
          AND t.tgattr::text = ''
          AND t.tgqual IS NOT NULL
          AND t.tgfoid = pg_catalog.to_regprocedure(
              'public.psp_advance_client_import_revision()'
          )
    )
    """
)

def require_client_encryption_ready(cur, environ):
    """Return validated configuration only when safeguards exist."""

    config = load_client_field_runtime_config(environ)

    try:
        cur.execute(_READINESS_SQL)
        result = cur.fetchone()

    except Exception:
        raise ClientFieldCryptoError(
            "Client encryption database readiness could not be verified."
        ) from None

    if (
        not isinstance(result, (tuple, list))
        or len(result) != 1
        or result[0] is not True
    ):
        raise ClientFieldCryptoError(
            "Client encryption database safeguards are unavailable."
        )

    return config
