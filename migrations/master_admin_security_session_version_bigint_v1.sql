-- Peach Suite Pro
-- Master Admin security session version compatibility.
--
-- Align native login challenge, API session and APNs
-- device snapshots with users.security_session_version.
--
-- Requires:
--   mfa_recovery_v2.sql
--   master_admin_api_auth_v1.sql
--   master_admin_apns_devices_v1.sql
--
-- Preserves existing values, defaults and constraints.
-- Does not increment security versions or enable pushes.

BEGIN;

DO $migration$
DECLARE
    target RECORD;
    actual_type TEXT;
BEGIN
    SELECT data_type
    INTO actual_type
    FROM information_schema.columns
    WHERE table_schema = 'public'
      AND table_name = 'users'
      AND column_name = 'security_session_version';

    IF actual_type IS DISTINCT FROM 'bigint' THEN
        RAISE EXCEPTION
            'Unexpected users security session version type';
    END IF;

    FOR target IN
        SELECT *
        FROM (
            VALUES
                (
                    'master_admin_api_login_challenges',
                    'security_session_version'
                ),
                (
                    'master_admin_api_sessions',
                    'security_session_version'
                ),
                (
                    'master_admin_apns_devices',
                    'registered_security_session_version'
                )
        ) AS targets(table_name, column_name)
    LOOP
        SELECT c.data_type
        INTO actual_type
        FROM information_schema.columns c
        WHERE c.table_schema = 'public'
          AND c.table_name = target.table_name
          AND c.column_name = target.column_name;

        IF actual_type = 'integer' THEN
            EXECUTE format(
                'ALTER TABLE public.%I '
                'ALTER COLUMN %I TYPE BIGINT',
                target.table_name,
                target.column_name
            );

            RAISE NOTICE
                'Widened %.% to BIGINT',
                target.table_name,
                target.column_name;

        ELSIF actual_type = 'bigint' THEN
            RAISE NOTICE
                'Already BIGINT: %.%',
                target.table_name,
                target.column_name;

        ELSE
            RAISE EXCEPTION
                'Unexpected column type for %.%: %',
                target.table_name,
                target.column_name,
                actual_type;
        END IF;
    END LOOP;
END;
$migration$;

COMMIT;
