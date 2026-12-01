-- Peach Suite Pro Master Admin APNs device registration.
-- Stores only encrypted APNs tokens, never plaintext.
-- This migration does not enable push delivery.

CREATE TABLE IF NOT EXISTS master_admin_apns_devices (
    master_admin_apns_device_id BIGSERIAL PRIMARY KEY,

    master_admin_user_id INTEGER NOT NULL
        REFERENCES users(user_id) ON DELETE CASCADE,

    -- The creating API session may expire and later be deleted.
    -- Device authorization has its own explicit revocation lifecycle.
    master_admin_api_session_id BIGINT
        REFERENCES master_admin_api_sessions(
            master_admin_api_session_id
        ) ON DELETE SET NULL,

    -- Capture authorization at registration time.
    -- Registration must obtain these values from the verified
    -- server-side session, never client-provided JSON.
    registered_security_session_version INTEGER NOT NULL
        CHECK (registered_security_session_version >= 0),

    -- Matches the existing API session's ISO-formatted
    -- password_changed_at marker. NULL is a valid snapshot
    -- when the underlying password timestamp is NULL.
    registered_password_changed_at_marker VARCHAR(64),

    installation_id UUID NOT NULL,

    api_environment VARCHAR(16) NOT NULL
        CHECK (api_environment IN ('local', 'live')),

    apns_environment VARCHAR(16) NOT NULL
        CHECK (apns_environment IN ('development', 'production')),

    bundle_identifier VARCHAR(255) NOT NULL
        CHECK (LENGTH(TRIM(bundle_identifier)) > 0),

    device_token_hmac CHAR(64) NOT NULL,

    device_token_ciphertext TEXT NOT NULL
        CHECK (LENGTH(device_token_ciphertext) > 0),

    push_enabled BOOLEAN NOT NULL DEFAULT FALSE,

    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    revoked_at TIMESTAMPTZ,
    revoked_reason VARCHAR(80),

    CONSTRAINT master_admin_apns_revoked_disabled
        CHECK (revoked_at IS NULL OR push_enabled = FALSE)
);

-- A device installation has at most one active registration
-- per PSP environment.
CREATE UNIQUE INDEX IF NOT EXISTS
    master_admin_apns_active_installation_uidx
ON master_admin_apns_devices (
    api_environment,
    installation_id
)
WHERE revoked_at IS NULL;

-- Prevent duplicate active delivery destinations.
CREATE UNIQUE INDEX IF NOT EXISTS
    master_admin_apns_active_token_uidx
ON master_admin_apns_devices (
    api_environment,
    apns_environment,
    bundle_identifier,
    device_token_hmac
)
WHERE revoked_at IS NULL;

-- Locate eligible devices for authenticated Master Admin alerts.
CREATE INDEX IF NOT EXISTS
    master_admin_apns_active_user_idx
ON master_admin_apns_devices (
    master_admin_user_id,
    api_environment
)
WHERE push_enabled = TRUE AND revoked_at IS NULL;

-- Session revocation, authorization, and APNs delivery eligibility
-- will be enforced in the application service, not assumed from
-- the existence of this database record.
