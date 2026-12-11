BEGIN;

SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

LOCK TABLE public.import_runs,
           public.import_run_rows
IN ACCESS EXCLUSIVE MODE;

-- The existing payload and identity guards must already
-- be active before metadata activation.

DO $$
BEGIN

    IF NOT EXISTS (
        SELECT 1
        FROM pg_catalog.pg_trigger
        WHERE tgrelid = 'public.import_run_rows'::regclass
          AND tgname = 'trg_psp_client_import_storage'
          AND tgenabled IN ('O', 'A')
          AND NOT tgisinternal
    ) THEN
        RAISE EXCEPTION
            'Client import storage guard is not active.';
    END IF;

    IF NOT EXISTS (
        SELECT 1
        FROM pg_catalog.pg_trigger
        WHERE tgrelid = 'public.import_runs'::regclass
          AND tgname = 'trg_psp_client_import_run_identity'
          AND tgenabled IN ('O', 'A')
          AND NOT tgisinternal
    ) THEN
        RAISE EXCEPTION
            'Client import identity guard is not active.';
    END IF;

END
$$;

-- Client runs require encrypted metadata.
-- Other import categories retain their existing state.

ALTER TABLE public.import_runs
    ADD CONSTRAINT chk_client_import_run_metadata_active
    CHECK (
        (
            entity_type = 'clients'
            AND client_import_metadata_state = 1
        )
        OR
        (
            entity_type <> 'clients'
            AND client_import_metadata_state = 0
        )
    );

-- Metadata must have the same protected storage state
-- as the source and mapped payloads.

ALTER TABLE public.import_run_rows
    ADD CONSTRAINT chk_client_import_row_metadata_active
    CHECK (
        client_import_metadata_state
        = client_import_storage_state
    );

COMMIT;
