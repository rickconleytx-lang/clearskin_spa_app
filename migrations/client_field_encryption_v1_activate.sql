-- =========================================================
-- PEACH SUITE PRO CLIENT FIELD ENCRYPTION V1
-- ACTIVATION MIGRATION
--
-- Execute only after controlled data migration,
-- cryptographic verification, application compatibility
-- verification, backup verification and approval.
--
-- This migration does not encrypt existing values.
-- =========================================================

BEGIN;

SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

LOCK TABLE
    public.client_health_profile,
    public.import_runs,
    public.import_run_rows
IN ACCESS EXCLUSIVE MODE;

-- Activation must not proceed while legacy Client
-- health or import records remain.

DO $$
BEGIN
    IF EXISTS (
        SELECT 1
        FROM public.client_health_profile
        WHERE client_field_storage_state <> 1
    ) THEN
        RAISE EXCEPTION
            'Client field migration is incomplete.'
            USING ERRCODE = '23514';
    END IF;

    IF EXISTS (
        SELECT 1
        FROM public.import_run_rows rr
        LEFT JOIN public.import_runs r
            ON r.import_run_id = rr.import_run_id
        WHERE
            r.import_run_id IS NULL
            OR (
                lower(btrim(r.entity_type)) = 'clients'
                AND (
                    rr.client_import_storage_state <> 1
                    OR rr.spa_id <> r.spa_id
                    OR rr.business_unit_id <> r.business_unit_id
                )
            )
            OR (
                lower(btrim(r.entity_type)) <> 'clients'
                AND rr.client_import_storage_state <> 0
            )
    ) THEN
        RAISE EXCEPTION
            'Client import migration is incomplete or inconsistent.'
            USING ERRCODE = '23514';
    END IF;
END
$$;

-- Require encrypted storage for all health records.
-- Keep the preparation default of zero deliberately.
-- Old inserts omitting the state will fail.

ALTER TABLE public.client_health_profile
    ADD CONSTRAINT chk_client_field_encryption_active
    CHECK (client_field_storage_state = 1);

-- Protect the identity used by authenticated encryption.

CREATE FUNCTION public.psp_guard_encrypted_health_identity()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, public
AS $$
BEGIN
    IF NEW.spa_id IS DISTINCT FROM OLD.spa_id
       OR NEW.client_id IS DISTINCT FROM OLD.client_id
    THEN
        RAISE EXCEPTION
            'Encrypted client identity cannot be reassigned.'
            USING ERRCODE = '23514';
    END IF;

    RETURN NEW;
END
$$;

CREATE TRIGGER trg_psp_encrypted_health_identity
BEFORE UPDATE ON public.client_health_profile
FOR EACH ROW
EXECUTE FUNCTION
    public.psp_guard_encrypted_health_identity();

-- Prevent Client import runs from changing the
-- identity or entity type used by their encrypted rows.

CREATE FUNCTION public.psp_guard_client_import_run_identity()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, public
AS $$
BEGIN
    IF lower(btrim(OLD.entity_type)) = 'clients'
       OR lower(btrim(NEW.entity_type)) = 'clients'
    THEN
        IF NEW.import_run_id
                IS DISTINCT FROM OLD.import_run_id
           OR NEW.spa_id
                IS DISTINCT FROM OLD.spa_id
           OR NEW.business_unit_id
                IS DISTINCT FROM OLD.business_unit_id
           OR NEW.entity_type
                IS DISTINCT FROM OLD.entity_type
        THEN
            RAISE EXCEPTION
                'Protected import run identity cannot be reassigned.'
                USING ERRCODE = '23514';
        END IF;
    END IF;

    RETURN NEW;
END
$$;

CREATE TRIGGER trg_psp_client_import_run_identity
BEFORE UPDATE ON public.import_runs
FOR EACH ROW
EXECUTE FUNCTION
    public.psp_guard_client_import_run_identity();

-- Enforce Client-specific import encryption.
-- Leave all non-Client import categories at state zero.

CREATE FUNCTION public.psp_guard_client_import_storage()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, public
AS $$
DECLARE
    parent_type TEXT;
    parent_spa_id INTEGER;
    parent_unit_id INTEGER;
BEGIN

    IF TG_OP = 'UPDATE' THEN
        IF OLD.client_import_storage_state = 1 THEN
            IF NEW.client_import_storage_state <> 1
               OR NEW.import_run_id
                    IS DISTINCT FROM OLD.import_run_id
               OR NEW.import_run_row_id
                    IS DISTINCT FROM OLD.import_run_row_id
               OR NEW.spa_id
                    IS DISTINCT FROM OLD.spa_id
               OR NEW.business_unit_id
                    IS DISTINCT FROM OLD.business_unit_id
               OR NEW.source_row_number
                    IS DISTINCT FROM OLD.source_row_number
            THEN
                RAISE EXCEPTION
                    'Protected import storage cannot be downgraded or reassigned.'
                    USING ERRCODE = '23514';
            END IF;
        END IF;
    END IF;

    SELECT
        lower(btrim(entity_type)),
        spa_id,
        business_unit_id
    INTO
        parent_type,
        parent_spa_id,
        parent_unit_id
    FROM public.import_runs
    WHERE import_run_id = NEW.import_run_id
    FOR SHARE;

    IF NOT FOUND THEN
        RAISE EXCEPTION
            'Import run is unavailable.'
            USING ERRCODE = '23514';
    END IF;

    IF parent_type = 'clients' THEN

        IF NEW.client_import_storage_state <> 1
           OR NEW.spa_id <> parent_spa_id
           OR NEW.business_unit_id <> parent_unit_id
        THEN
            RAISE EXCEPTION
                'Client import requires protected storage and matching workspace.'
                USING ERRCODE = '23514';
        END IF;

    ELSE

        IF NEW.client_import_storage_state <> 0 THEN
            RAISE EXCEPTION
                'Unexpected non-Client import storage state.'
                USING ERRCODE = '23514';
        END IF;

    END IF;

    RETURN NEW;
END
$$;

CREATE TRIGGER trg_psp_client_import_storage
BEFORE INSERT OR UPDATE ON public.import_run_rows
FOR EACH ROW
EXECUTE FUNCTION
    public.psp_guard_client_import_storage();

COMMIT;
