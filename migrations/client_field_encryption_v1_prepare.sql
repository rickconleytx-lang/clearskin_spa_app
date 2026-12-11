-- =========================================================
-- PEACH SUITE PRO CLIENT FIELD ENCRYPTION V1
-- PREPARATION MIGRATION
--
-- Additive schema preparation only.
-- Does not encrypt, delete, or replace existing client data.
-- Does not activate encryption.
--
-- Storage state:
--   0 = legacy storage
--   1 = encrypted storage version 1
--
-- Do not execute until separately reviewed and tested.
-- =========================================================

BEGIN;

SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

-- Client health profile storage state.

ALTER TABLE client_health_profile
    ADD COLUMN client_field_storage_state
        SMALLINT NOT NULL DEFAULT 0,

    ADD CONSTRAINT chk_client_field_storage_state
        CHECK (
            client_field_storage_state IN (0, 1)
        ),

    ADD CONSTRAINT chk_client_field_storage_format
        CHECK (
            client_field_storage_state = 0
            OR (
                (
                    allergies IS NULL
                    OR allergies ~
                    '^pspcf1[.][A-Za-z0-9_-]{1,32}[.][A-Za-z0-9_-]{16}[.][A-Za-z0-9_-]{22,}={0,2}$'
                )
                AND
                (
                    medications IS NULL
                    OR medications ~
                    '^pspcf1[.][A-Za-z0-9_-]{1,32}[.][A-Za-z0-9_-]{16}[.][A-Za-z0-9_-]{22,}={0,2}$'
                )
            )
        );

COMMENT ON COLUMN
    client_health_profile.client_field_storage_state
IS
    '0=legacy; 1=encrypted allergies and medications.';

-- Client import staging storage state.
-- Non-client import categories retain state 0.
-- Source and mapped payloads must transition together.

ALTER TABLE import_run_rows
    ADD COLUMN client_import_storage_state
        SMALLINT NOT NULL DEFAULT 0,

    ADD CONSTRAINT chk_client_import_storage_state
        CHECK (
            client_import_storage_state IN (0, 1)
        ),

    ADD CONSTRAINT chk_client_import_storage_format
        CHECK (
            client_import_storage_state = 0
            OR (
                jsonb_typeof(
                    source_data -> 'psp_encrypted_payload'
                ) IS NOT DISTINCT FROM 'string'

                AND source_data = jsonb_build_object(
                    'psp_encrypted_payload',
                    source_data -> 'psp_encrypted_payload'
                )

                AND COALESCE(
                    (source_data ->> 'psp_encrypted_payload')
                    ~ '^pspcf1[.][A-Za-z0-9_-]{1,32}[.][A-Za-z0-9_-]{16}[.][A-Za-z0-9_-]{22,}={0,2}$',
                    FALSE
                )

                AND jsonb_typeof(
                    mapped_data -> 'psp_encrypted_payload'
                ) IS NOT DISTINCT FROM 'string'

                AND mapped_data = jsonb_build_object(
                    'psp_encrypted_payload',
                    mapped_data -> 'psp_encrypted_payload'
                )

                AND COALESCE(
                    (mapped_data ->> 'psp_encrypted_payload')
                    ~ '^pspcf1[.][A-Za-z0-9_-]{1,32}[.][A-Za-z0-9_-]{16}[.][A-Za-z0-9_-]{22,}={0,2}$',
                    FALSE
                )
            )
        );

COMMENT ON COLUMN
    import_run_rows.client_import_storage_state
IS
    '0=legacy; 1=encrypted Client import JSON payloads.';

COMMIT;
