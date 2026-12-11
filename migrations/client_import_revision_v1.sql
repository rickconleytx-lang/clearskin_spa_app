-- Durable Client Import optimistic concurrency revision.
-- Apply only after the encryption storage migrations.
-- Existing Client Import Run mutations advance this revision.
-- Non-Client Import updates remain unchanged.

BEGIN;

SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

LOCK TABLE public.import_runs IN ACCESS EXCLUSIVE MODE;

ALTER TABLE public.import_runs
    ADD COLUMN client_import_revision BIGINT
        NOT NULL DEFAULT 1;

ALTER TABLE public.import_runs
    ADD CONSTRAINT chk_client_import_revision_positive
        CHECK (client_import_revision > 0);

CREATE FUNCTION public.psp_advance_client_import_revision()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, public
AS $$
BEGIN
    NEW.client_import_revision :=
        OLD.client_import_revision + 1;

    RETURN NEW;
END
$$;

CREATE TRIGGER trg_psp_client_import_revision
BEFORE UPDATE ON public.import_runs
FOR EACH ROW
WHEN (OLD.entity_type = 'clients')
EXECUTE FUNCTION
    public.psp_advance_client_import_revision();

COMMIT;
