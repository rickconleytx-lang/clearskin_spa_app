"""Controlled conversion of legacy Client health storage.

This utility never opens a database connection, loads environment
secrets, applies migrations, or activates encryption.

The caller supplies a validated encryption configuration and a
dedicated idle database connection.

The current migration group is intentionally limited to Allergies
and Medications. Future groups require reviewed storage transitions.
"""

from psycopg2 import sql
from psycopg2.extensions import TRANSACTION_STATUS_IDLE

from services.client_field_key_config import ClientFieldKeyConfig

from services.client_field_storage import (
    get_protected_health_columns,
    migrate_legacy_health_fields,
    decrypt_health_fields,
)


class ClientFieldConversionError(RuntimeError):
    """Sanitized conversion failure."""


_APPROVED_FIELDS = frozenset({
    "allergies",
    "medications",
})


def _require(condition, message):
    if not condition:
        raise ClientFieldConversionError(message)


def _configure_transaction(cur):
    cur.execute("""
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
         AND settings.unit = 'ms'
    """)

    cur.execute("SET LOCAL search_path TO pg_catalog, public")

    cur.execute("""
        LOCK TABLE public.client_health_profile,
                   public.import_runs,
                   public.import_run_rows
        IN ACCESS EXCLUSIVE MODE
    """)


def _verify_prepared(cur):
    cur.execute("""
        SELECT NOT EXISTS (
            SELECT 1
            FROM (
                VALUES
                    ('public.client_health_profile'::regclass,
                     'chk_client_field_storage_state'),
                    ('public.client_health_profile'::regclass,
                     'chk_client_field_storage_format'),
                    ('public.import_run_rows'::regclass,
                     'chk_client_import_storage_state'),
                    ('public.import_run_rows'::regclass,
                     'chk_client_import_storage_format'),
                    ('public.import_runs'::regclass,
                     'chk_client_import_run_metadata_state'),
                    ('public.import_runs'::regclass,
                     'chk_client_import_run_metadata_format'),
                    ('public.import_run_rows'::regclass,
                     'chk_client_import_row_metadata_state'),
                    ('public.import_run_rows'::regclass,
                     'chk_client_import_row_metadata_format')
            ) AS required(relation_id, constraint_name)
            WHERE NOT EXISTS (
                SELECT 1
                FROM pg_catalog.pg_constraint AS c
                WHERE c.conrelid = required.relation_id
                  AND c.conname = required.constraint_name
                  AND c.contype = 'c'
                  AND c.convalidated
                  AND c.conenforced
            )
        )
        AND NOT EXISTS (
            SELECT 1
            FROM pg_catalog.pg_constraint AS c
            WHERE c.conrelid IN (
                'public.client_health_profile'::regclass,
                'public.import_runs'::regclass,
                'public.import_run_rows'::regclass
            )
            AND c.conname IN (
                'chk_client_field_encryption_active',
                'chk_client_import_run_metadata_active',
                'chk_client_import_row_metadata_active',
                'chk_client_import_revision_positive'
            )
        )
    """)

    _require(
        cur.fetchone() == (True,),
        "Expected prepared migration state unavailable."
    )


def _inventory(cur):
    cur.execute("""
        SELECT
            (SELECT count(*)
             FROM public.client_health_profile),

            (SELECT count(*)
             FROM public.import_runs),

            (SELECT count(*)
             FROM public.import_run_rows),

            (SELECT count(*)
             FROM public.import_runs
             WHERE lower(btrim(entity_type)) = 'clients'
                OR entity_type IS NULL
                OR btrim(entity_type) = ''),

            (SELECT count(*)
             FROM public.import_run_rows AS rr
             LEFT JOIN public.import_runs AS r
               ON r.import_run_id = rr.import_run_id
             WHERE r.import_run_id IS NULL),

            (SELECT count(*)
             FROM public.import_runs
             WHERE client_import_metadata_state
                       IS DISTINCT FROM 0
                OR client_import_metadata IS NOT NULL),

            (SELECT count(*)
             FROM public.import_run_rows
             WHERE client_import_storage_state
                       IS DISTINCT FROM 0
                OR client_import_metadata_state
                       IS DISTINCT FROM 0
                OR client_import_metadata IS NOT NULL)
    """)

    return cur.fetchone()


def _control_snapshot(cur):
    """Compare unrelated import records without returning their values."""

    cur.execute("""
        SELECT import_run_id,
               sha256(convert_to(to_jsonb(r)::text, 'UTF8'))
        FROM public.import_runs AS r
        ORDER BY import_run_id
    """)

    runs = tuple(
        (identity, bytes(digest))
        for identity, digest in cur.fetchall()
    )

    cur.execute("""
        SELECT import_run_row_id,
               sha256(convert_to(to_jsonb(r)::text, 'UTF8'))
        FROM public.import_run_rows AS r
        ORDER BY import_run_row_id
    """)

    rows = tuple(
        (identity, bytes(digest))
        for identity, digest in cur.fetchall()
    )

    return runs, rows


def _health_rows(cur, columns):
    """Return protected values plus an unrelated-field fingerprint."""

    selected = sql.SQL(", ").join(
        sql.Identifier("h", name)
        for name in columns
    )

    query = sql.SQL("""
        SELECT h.health_profile_id,
               h.spa_id,
               h.client_id,
               h.client_field_storage_state,
               {},
               sha256(
                   convert_to(
                       (
                           to_jsonb(h) - %s::text[]
                       )::text,
                       'UTF8'
                   )
               )
        FROM public.client_health_profile AS h
        ORDER BY h.health_profile_id
    """).format(selected)

    excluded = [
        *columns,
        "client_field_storage_state"
    ]

    cur.execute(query, (excluded,))

    return cur.fetchall()


def _stage_health_record(cur, row, columns, config):
    profile, spa, client, legacy_state = row[:4]

    _require(
        all(
            type(value) is int and value > 0
            for value in (profile, spa, client)
        ),
        "Invalid health profile identity."
    )

    _require(
        type(legacy_state) is int and legacy_state == 0,
        "Health record is not in legacy storage state."
    )

    values = dict(zip(columns, row[4:-1]))

    state, encrypted = migrate_legacy_health_fields(
        values,
        storage_state=legacy_state,
        spa_id=spa,
        client_id=client,
        config=config
    )

    _require(
        state == 1 and set(encrypted) == set(columns),
        "Unexpected conversion result."
    )

    assignments = sql.SQL(", ").join(
        sql.SQL("{} = %s").format(sql.Identifier(name))
        for name in columns
    )

    statement = sql.SQL("""
        UPDATE public.client_health_profile
        SET {},
            client_field_storage_state = %s
        WHERE health_profile_id = %s
          AND spa_id = %s
          AND client_id = %s
          AND client_field_storage_state = 0
    """).format(assignments)

    cur.execute(
        statement,
        (
            *(encrypted[name] for name in columns),
            state, profile, spa, client
        )
    )

    _require(
        cur.rowcount == 1,
        "Health conversion update count mismatch."
    )


def _verify_health_record(original, converted, columns, config):
    _require(
        original[:3] == converted[:3],
        "Health profile identity changed."
    )

    _require(
        bytes(original[-1]) == bytes(converted[-1]),
        "Unrelated health profile fields changed."
    )

    before = dict(zip(columns, original[4:-1]))
    stored = dict(zip(columns, converted[4:-1]))

    recovered = decrypt_health_fields(
        stored,
        storage_state=converted[3],
        spa_id=converted[1],
        client_id=converted[2],
        config=config
    )

    _require(
        recovered == before,
        "Converted health values did not match original values."
    )

    for name in columns:
        if before[name] is not None:
            _require(
                stored[name] != before[name],
                "Protected value remains in legacy form."
            )


def convert_legacy_client_health(
    conn,
    config,
    *,
    expected_health_profiles,
    expected_import_runs,
    expected_import_rows,
    commit=False,
):
    """Convert and authenticate the approved legacy migration group.

    Default behavior stages, verifies, and rolls back the conversion.

    A permanent conversion requires commit=True. No automatic retry
    occurs if the commit outcome cannot be established.

    Existing Client import records are deliberately unsupported by
    this pilot utility and cause conversion to stop.
    """

    _require(
        isinstance(config, ClientFieldKeyConfig),
        "Validated encryption configuration required."
    )

    _require(
        type(commit) is bool,
        "Explicit conversion commit policy required."
    )

    counts = (
        expected_health_profiles,
        expected_import_runs,
        expected_import_rows
    )

    _require(
        all(type(value) is int and value >= 0 for value in counts)
        and expected_health_profiles > 0,
        "Invalid approved conversion counts."
    )

    _require(
        conn.closed == 0
        and conn.autocommit is False
        and conn.get_transaction_status()
            == TRANSACTION_STATUS_IDLE,
        "Dedicated idle database transaction required."
    )

    registered = get_protected_health_columns()

    _require(
        registered == _APPROVED_FIELDS,
        "Encryption registry requires migration scope review."
    )

    columns = tuple(sorted(registered))

    expected_inventory = (*counts, 0, 0, 0, 0)

    commit_attempted = False

    try:
        with conn.cursor() as cur:
            _configure_transaction(cur)
            _verify_prepared(cur)

            _require(
                _inventory(cur) == expected_inventory,
                "Approved conversion inventory does not match."
            )

            controls = _control_snapshot(cur)

            original = _health_rows(cur, columns)

            _require(
                len(original) == expected_health_profiles,
                "Health profile inventory changed."
            )

            _require(
                len({row[0] for row in original})
                    == len(original)
                and len({row[1:3] for row in original})
                    == len(original),
                "Duplicate health profile identity."
            )

            for row in original:
                _stage_health_record(
                    cur, row, columns, config
                )

            converted = _health_rows(cur, columns)

            _require(
                len(converted) == len(original),
                "Converted health profile count mismatch."
            )

            for old, new in zip(original, converted):
                _verify_health_record(
                    old, new, columns, config
                )

            _require(
                _control_snapshot(cur) == controls,
                "Unrelated import records changed."
            )

            _require(
                _inventory(cur) == expected_inventory,
                "Final conversion inventory changed."
            )

        if commit:
            commit_attempted = True
            conn.commit()
        else:
            conn.rollback()

    except BaseException as error:
        try:
            conn.rollback()
        except BaseException:
            raise ClientFieldConversionError(
                "Conversion transaction outcome requires review."
            ) from None

        if commit_attempted:
            raise ClientFieldConversionError(
                "Commit outcome uncertain; inspect database before retry."
            ) from None

        if isinstance(error, (KeyboardInterrupt, SystemExit)):
            raise

        if isinstance(error, ClientFieldConversionError):
            raise

        raise ClientFieldConversionError(
            "Protected conversion failed; transaction rolled back."
        ) from None

    return {
        "health_profiles_verified": expected_health_profiles,
        "protected_field_slots_verified":
            expected_health_profiles * len(columns),
        "import_runs_preserved": expected_import_runs,
        "import_rows_preserved": expected_import_rows,
        "committed": commit,
    }
