BEGIN;

SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

-- Preparation only. Existing metadata remains in its legacy
-- storage state until an authorized migration is performed.

ALTER TABLE public.import_runs
    ADD COLUMN client_import_metadata_state
        SMALLINT NOT NULL DEFAULT 0,
    ADD COLUMN client_import_metadata JSONB;

ALTER TABLE public.import_run_rows
    ADD COLUMN client_import_metadata_state
        SMALLINT NOT NULL DEFAULT 0,
    ADD COLUMN client_import_metadata JSONB;

ALTER TABLE public.import_runs
    ADD CONSTRAINT chk_client_import_run_metadata_state
    CHECK (
        client_import_metadata_state IN (0, 1)
    ),

    ADD CONSTRAINT chk_client_import_run_metadata_format
    CHECK (
        (
            client_import_metadata_state = 0
            AND client_import_metadata IS NULL
        )
        OR
        (
            client_import_metadata_state = 1
            AND entity_type = 'clients'
            AND COALESCE(
                source_filename = 'Protected client import'
                AND mapping_json = '{}'::jsonb
                AND options_json = '{}'::jsonb
                AND jsonb_typeof(
                    client_import_metadata
                ) = 'object'
                AND jsonb_typeof(
                    client_import_metadata
                    -> 'psp_encrypted_metadata'
                ) = 'string'
                AND client_import_metadata =
                    jsonb_build_object(
                        'psp_encrypted_metadata',
                        client_import_metadata
                        -> 'psp_encrypted_metadata'
                    )
                AND (
                    client_import_metadata
                    ->> 'psp_encrypted_metadata'
                ) ~ '^pspcf1[.][A-Za-z0-9_-]{1,32}[.][A-Za-z0-9_-]{16}[.][A-Za-z0-9_-]{22,}={0,2}$',
                FALSE
            )
        )
    );

ALTER TABLE public.import_run_rows
    ADD CONSTRAINT chk_client_import_row_metadata_state
    CHECK (
        client_import_metadata_state IN (0, 1)
    ),

    ADD CONSTRAINT chk_client_import_row_metadata_format
    CHECK (
        (
            client_import_metadata_state = 0
            AND client_import_metadata IS NULL
        )
        OR
        (
            client_import_metadata_state = 1
            AND COALESCE(
                validation_errors = '[]'::jsonb
                AND duplicate_details = '{}'::jsonb
                AND error_message IS NULL
                AND jsonb_typeof(
                    client_import_metadata
                ) = 'object'
                AND jsonb_typeof(
                    client_import_metadata
                    -> 'psp_encrypted_metadata'
                ) = 'string'
                AND client_import_metadata =
                    jsonb_build_object(
                        'psp_encrypted_metadata',
                        client_import_metadata
                        -> 'psp_encrypted_metadata'
                    )
                AND (
                    client_import_metadata
                    ->> 'psp_encrypted_metadata'
                ) ~ '^pspcf1[.][A-Za-z0-9_-]{1,32}[.][A-Za-z0-9_-]{16}[.][A-Za-z0-9_-]{22,}={0,2}$',
                FALSE
            )
        )
    );

COMMIT;
