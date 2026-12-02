-- Peach Suite Pro
-- Dedicated Master Admin APNs test notifications.
--
-- Requires master_admin_backup_recovery_alerts_v1.sql.
--
-- Preserves existing operational alert categories,
-- backup recovery severity rules, and delivery ledgers.
--
-- Does not register devices, enqueue notifications,
-- contact Apple, or activate automatic delivery.

BEGIN;

ALTER TABLE public.master_admin_alert_events
    DROP CONSTRAINT chk_master_admin_alert_event_category,
    DROP CONSTRAINT chk_master_admin_alert_event_severity;

ALTER TABLE public.master_admin_alert_events
    ADD CONSTRAINT chk_master_admin_alert_event_category
    CHECK (
        alert_category IN (
            'security',
            'system_integration',
            'account_lockout',
            'system_health',
            'push_test'
        )
    ),

    ADD CONSTRAINT chk_master_admin_alert_event_severity
    CHECK (
        (
            alert_category <> 'push_test'
            AND (
                severity IN ('WARNING', 'ERROR', 'ALERT')
                OR (
                    severity = 'INFO'
                    AND COALESCE(
                        alert_category = 'system_health'
                        AND source_category = 'SYSTEM'
                        AND source_related_type = 'backup_recovery',
                        FALSE
                    )
                )
            )
        )
        OR (
            alert_category = 'push_test'
            AND severity = 'INFO'
        )
    ),

    ADD CONSTRAINT chk_master_admin_apns_test_identity
    CHECK (
        (
            alert_category = 'push_test'
        ) = (
            source_related_type IS NOT DISTINCT FROM
                'master_admin_apns_push_test'
        )
        AND (
            alert_category <> 'push_test'
            OR COALESCE(
                source_category = 'APNS_TEST'
                AND alert_key = 'master_admin_apns_push_test'
                AND source_log_id IS NULL
                AND cooldown_minutes = 1,
                FALSE
            )
        )
    );

COMMENT ON CONSTRAINT chk_master_admin_alert_event_severity
ON public.master_admin_alert_events IS
    'INFO permitted only for explicit backup recovery '
    'and dedicated APNs push test notifications.';

COMMENT ON CONSTRAINT chk_master_admin_apns_test_identity
ON public.master_admin_alert_events IS
    'Dedicated APNs test notifications must use the '
    'reserved test category and source identity. '
    'Operational alerts cannot use the reserved test source.';

COMMIT;
