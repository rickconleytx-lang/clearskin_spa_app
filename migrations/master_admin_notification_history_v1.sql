-- Peach Suite Pro
-- Master Admin Notification History V1
--
-- Reuses authoritative Master Admin alert events.
-- Notification read status is independent of alert
-- acknowledgement, delivery status, and issue resolution.
--
-- This migration does not send notifications,
-- register devices, or enable APNs delivery.

BEGIN;

ALTER TABLE public.master_admin_alert_events
    ADD COLUMN IF NOT EXISTS
        notification_read_at TIMESTAMPTZ;

CREATE INDEX IF NOT EXISTS
    idx_psp_notification_history_owner_recent
ON public.master_admin_alert_events (
    master_admin_user_id,
    created_at DESC,
    master_admin_alert_event_id DESC
)
WHERE master_admin_user_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS
    idx_psp_notification_history_unread
ON public.master_admin_alert_events (
    master_admin_user_id,
    created_at DESC,
    master_admin_alert_event_id DESC
)
WHERE notification_read_at IS NULL
  AND master_admin_user_id IS NOT NULL;

COMMENT ON COLUMN
    public.master_admin_alert_events.notification_read_at
IS
    'When the owning Master Admin read this notification.
     Independent of operational alert acknowledgement,
     delivery status, and issue resolution.';

COMMIT;
