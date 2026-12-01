-- Peach Suite Pro — Master Admin APNs delivery ledger.
--
-- Depends on:
--   master_admin_alerting_v1.sql
--   master_admin_apns_devices_v1.sql
--
-- Do NOT add APNs to the existing email/SMS delivery table.
-- APNs requires one delivery record per alert and device.
--
-- This migration does not enqueue, transmit, or enable pushes.
-- No plaintext device credentials or notification payloads
-- are stored in this ledger.
--
-- 'accepted' means Apple accepted an APNs request.
-- It does NOT prove delivery to a device.
-- 'uncertain' is terminal; never retry automatically.

CREATE TABLE IF NOT EXISTS
    public.master_admin_apns_deliveries (
    master_admin_apns_delivery_id BIGSERIAL PRIMARY KEY,

    master_admin_alert_event_id BIGINT NOT NULL
        REFERENCES public.master_admin_alert_events(
            master_admin_alert_event_id
        ) ON DELETE CASCADE,

    master_admin_apns_device_id BIGINT NOT NULL
        REFERENCES public.master_admin_apns_devices(
            master_admin_apns_device_id
        ) ON DELETE CASCADE,

    status VARCHAR(16) NOT NULL DEFAULT 'pending'
        CHECK (
            status IN (
                'pending',
                'attempting',
                'accepted',
                'rejected',
                'skipped',
                'uncertain'
            )
        ),

    attempt_count SMALLINT NOT NULL DEFAULT 0
        CHECK (attempt_count IN (0, 1)),

    -- Correlation identifier, not a provider idempotency guarantee.
    request_apns_id UUID UNIQUE,

    -- Only controlled provider reason codes, never raw responses.
    provider_reason VARCHAR(80),

    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    attempted_at TIMESTAMPTZ,
    accepted_at TIMESTAMPTZ,
    finalized_at TIMESTAMPTZ,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT uq_psp_apns_delivery_event_device
        UNIQUE (
            master_admin_alert_event_id,
            master_admin_apns_device_id
        ),

    CONSTRAINT chk_psp_apns_delivery_lifecycle
        CHECK (
            (
                status = 'pending'
                AND attempt_count = 0
                AND request_apns_id IS NULL
                AND attempted_at IS NULL
                AND finalized_at IS NULL
            )
            OR (
                status = 'skipped'
                AND attempt_count = 0
                AND request_apns_id IS NULL
                AND attempted_at IS NULL
                AND finalized_at IS NOT NULL
            )
            OR (
                status = 'attempting'
                AND attempt_count = 1
                AND request_apns_id IS NOT NULL
                AND attempted_at IS NOT NULL
                AND finalized_at IS NULL
            )
            OR (
                status IN (
                    'accepted', 'rejected', 'uncertain'
                )
                AND attempt_count = 1
                AND request_apns_id IS NOT NULL
                AND attempted_at IS NOT NULL
                AND finalized_at IS NOT NULL
            )
        ),

    CONSTRAINT chk_psp_apns_delivery_accepted_at
        CHECK (
            (status = 'accepted')
            = (accepted_at IS NOT NULL)
        ),

    CONSTRAINT chk_psp_apns_delivery_time_order
        CHECK (
            updated_at >= created_at
            AND (
                attempted_at IS NULL
                OR attempted_at >= created_at
            )
            AND (
                finalized_at IS NULL
                OR finalized_at >= COALESCE(
                    attempted_at, created_at
                )
            )
        ),

    CONSTRAINT chk_psp_apns_delivery_reason
        CHECK (
            provider_reason IS NULL
            OR status IN (
                'rejected', 'uncertain', 'skipped'
            )
        )
);

CREATE INDEX IF NOT EXISTS
    idx_psp_apns_delivery_pending
ON public.master_admin_apns_deliveries (
    created_at,
    master_admin_apns_delivery_id
)
WHERE status = 'pending';

CREATE INDEX IF NOT EXISTS
    idx_psp_apns_delivery_attempting
ON public.master_admin_apns_deliveries (
    attempted_at,
    master_admin_apns_delivery_id
)
WHERE status = 'attempting';

-- Enforce ownership and legal status transitions in PostgreSQL.
-- Application code must additionally check current notification
-- preferences and device authorization before submission.

CREATE OR REPLACE FUNCTION
    public.psp_master_admin_apns_delivery_guard()
RETURNS trigger
LANGUAGE plpgsql
AS $function$
DECLARE
    event_owner INTEGER;
    device_owner INTEGER;
BEGIN
    IF TG_OP = 'INSERT' THEN
        SELECT e.master_admin_user_id
        INTO event_owner
        FROM public.master_admin_alert_events e
        WHERE e.master_admin_alert_event_id =
            NEW.master_admin_alert_event_id
        FOR SHARE;

        SELECT d.master_admin_user_id
        INTO device_owner
        FROM public.master_admin_apns_devices d
        WHERE d.master_admin_apns_device_id =
            NEW.master_admin_apns_device_id
        FOR SHARE;

        IF event_owner IS NULL
           OR device_owner IS NULL
           OR event_owner IS DISTINCT FROM device_owner
        THEN
            RAISE EXCEPTION
                'APNs event and device ownership mismatch'
                USING ERRCODE = '23514';
        END IF;

        IF NEW.status <> 'pending' THEN
            RAISE EXCEPTION
                'New APNs deliveries must start pending'
                USING ERRCODE = '23514';
        END IF;

        RETURN NEW;
    END IF;

    IF TG_OP = 'UPDATE' THEN
        IF NEW.master_admin_alert_event_id
                IS DISTINCT FROM OLD.master_admin_alert_event_id
           OR NEW.master_admin_apns_device_id
                IS DISTINCT FROM OLD.master_admin_apns_device_id
        THEN
            RAISE EXCEPTION
                'APNs delivery identity cannot change'
                USING ERRCODE = '23514';
        END IF;

        -- Once an attempt begins, its correlation identifier and
        -- attempt metadata cannot be replaced or reset.
        IF OLD.status <> 'pending' AND (
            NEW.request_apns_id
                IS DISTINCT FROM OLD.request_apns_id
            OR NEW.attempt_count
                IS DISTINCT FROM OLD.attempt_count
            OR NEW.attempted_at
                IS DISTINCT FROM OLD.attempted_at
        ) THEN
            RAISE EXCEPTION
                'APNs delivery attempt metadata is immutable'
                USING ERRCODE = '23514';
        END IF;

        -- Terminal outcomes cannot be reopened or edited.
        IF OLD.status IN (
            'accepted', 'rejected', 'skipped', 'uncertain'
        ) AND NEW IS DISTINCT FROM OLD THEN
            RAISE EXCEPTION
                'Terminal APNs delivery cannot be reopened'
                USING ERRCODE = '23514';
        END IF;

        IF NEW.status IS DISTINCT FROM OLD.status THEN
            IF NOT (
                (
                    OLD.status = 'pending'
                    AND NEW.status IN ('attempting', 'skipped')
                )
                OR (
                    OLD.status = 'attempting'
                    AND NEW.status IN (
                        'accepted', 'rejected', 'uncertain'
                    )
                )
            ) THEN
                RAISE EXCEPTION
                    'Invalid APNs delivery status transition'
                    USING ERRCODE = '23514';
            END IF;
        END IF;

        RETURN NEW;
    END IF;

    RETURN NULL;
END;
$function$;

DO $install$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_trigger
        WHERE tgrelid =
            'public.master_admin_apns_deliveries'::regclass
          AND tgname = 'psp_master_admin_apns_delivery_guard'
    ) THEN
        EXECUTE $ddl$
            CREATE TRIGGER
                psp_master_admin_apns_delivery_guard
            BEFORE INSERT OR UPDATE
            ON public.master_admin_apns_deliveries
            FOR EACH ROW
            EXECUTE FUNCTION
                public.psp_master_admin_apns_delivery_guard()
        $ddl$;
    END IF;
END;
$install$;
