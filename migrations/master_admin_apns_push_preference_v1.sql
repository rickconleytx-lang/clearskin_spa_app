-- Peach Suite Pro Master Admin APNs push preference.
--
-- Requires master_admin_notification_settings_v1.sql.
--
-- Push notifications are independently opt-in.
-- Existing and newly created settings default to OFF.
--
-- Device-level APNs consent is separate and also required.
-- This migration does not enable sending or update preferences.
--
-- The application must explicitly authorize any future change
-- to this preference and must recheck it before each APNs send.

ALTER TABLE public.master_admin_notification_settings
    ADD COLUMN IF NOT EXISTS
    push_alerts_enabled BOOLEAN NOT NULL DEFAULT FALSE;

-- Fail closed if a pre-existing column has an unexpected
-- type, nullability, or default. Do not silently change it.
DO $validate$
DECLARE
    column_ok BOOLEAN;
BEGIN
    SELECT
        a.atttypid = 'pg_catalog.bool'::regtype
        AND a.attnotnull
        AND COALESCE(
            pg_get_expr(d.adbin, d.adrelid),
            ''
        ) IN ('false', 'false::boolean')
    INTO column_ok
    FROM pg_attribute a
    LEFT JOIN pg_attrdef d
      ON d.adrelid = a.attrelid
     AND d.adnum = a.attnum
    WHERE a.attrelid =
        'public.master_admin_notification_settings'::regclass
      AND a.attname = 'push_alerts_enabled'
      AND NOT a.attisdropped;

    IF column_ok IS DISTINCT FROM TRUE THEN
        RAISE EXCEPTION
            'APNs push preference schema is not fail-closed'
            USING ERRCODE = '23514';
    END IF;
END;
$validate$;

COMMENT ON COLUMN
    public.master_admin_notification_settings.push_alerts_enabled
IS
    'Master Admin APNs push opt-in. Defaults OFF. Device consent, '
    'category preference, and authorization are also required.';
