-- Peach Suite Pro Master Admin APNs security revocation.
--
-- Apply only AFTER master_admin_apns_devices_v1.sql.
-- No Apple delivery or notification sending occurs here.
--
-- Revocation is part of the same transaction as the account change.
-- Rolled-back account changes also roll back device revocations.

CREATE OR REPLACE FUNCTION
    public.psp_master_admin_apns_revoke_on_user_security_change()
RETURNS trigger
LANGUAGE plpgsql
AS $function$
BEGIN
    UPDATE public.master_admin_apns_devices
    SET
        push_enabled = FALSE,
        revoked_at = NOW(),
        revoked_reason = 'account_security_changed',
        updated_at = NOW()
    WHERE master_admin_user_id = NEW.user_id
      AND revoked_at IS NULL;

    RETURN NEW;
END;
$function$;

-- Idempotent installation. Never remove an existing trigger.

DO $install$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_trigger
        WHERE tgrelid = 'public.users'::regclass
          AND tgname =
              'psp_master_admin_apns_account_security_changed'
    ) THEN
        EXECUTE $ddl$
            CREATE TRIGGER
                psp_master_admin_apns_account_security_changed
            AFTER UPDATE ON public.users
            FOR EACH ROW
            WHEN (
                OLD.active IS DISTINCT FROM NEW.active
                OR OLD.role IS DISTINCT FROM NEW.role
                OR OLD.must_change_password
                    IS DISTINCT FROM NEW.must_change_password
                OR OLD.security_session_version
                    IS DISTINCT FROM NEW.security_session_version
                OR OLD.password_changed_at
                    IS DISTINCT FROM NEW.password_changed_at
                OR OLD.password_hash
                    IS DISTINCT FROM NEW.password_hash
            )
            EXECUTE FUNCTION
                public.psp_master_admin_apns_revoke_on_user_security_change()
        $ddl$;
    END IF;
END;
$install$;
