BEGIN;

CREATE TABLE master_admin_backup_requests (
    id UUID PRIMARY KEY,
    idempotency_key UUID NOT NULL,

    requested_by TEXT NOT NULL
        CHECK (length(btrim(requested_by)) BETWEEN 1 AND 128),

    request_source TEXT NOT NULL
        CHECK (request_source IN ('web', 'swift')),

    requested_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    expires_at TIMESTAMPTZ NOT NULL,

    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN (
            'pending',
            'accepted',
            'running',
            'succeeded',
            'failed',
            'expired',
            'unverified'
        )),

    claimed_by TEXT,
    claimed_at TIMESTAMPTZ,
    started_at TIMESTAMPTZ,
    finished_at TIMESTAMPTZ,

    icloud_status TEXT NOT NULL DEFAULT 'unknown'
        CHECK (icloud_status IN ('unknown', 'success', 'failed')),

    peachvault_status TEXT NOT NULL DEFAULT 'unknown'
        CHECK (peachvault_status IN ('unknown', 'success', 'failed')),

    failure_code TEXT,

    UNIQUE (requested_by, idempotency_key),

    CHECK (expires_at > requested_at),

    CHECK (
        (claimed_by IS NULL) = (claimed_at IS NULL)
    ),

    CHECK (
        claimed_at IS NULL OR
        (
            claimed_at >= requested_at
            AND claimed_at < expires_at
        )
    ),

    CHECK (
        started_at IS NULL OR
        (
            claimed_at IS NOT NULL
            AND started_at >= claimed_at
        )
    ),

    CHECK (
        finished_at IS NULL OR
        (
            finished_at >= requested_at
            AND (claimed_at IS NULL OR finished_at >= claimed_at)
            AND (started_at IS NULL OR finished_at >= started_at)
        )
    ),

    CHECK (
        (status IN ('pending', 'accepted', 'running'))
        = (finished_at IS NULL)
    ),

    CHECK (
        status <> 'pending'
        OR (claimed_at IS NULL AND started_at IS NULL)
    ),

    CHECK (
        status <> 'accepted'
        OR (claimed_at IS NOT NULL AND started_at IS NULL)
    ),

    CHECK (
        status <> 'running'
        OR started_at IS NOT NULL
    ),

    CHECK (
        status <> 'expired'
        OR (claimed_at IS NULL AND started_at IS NULL)
    ),

    CHECK (
        status <> 'succeeded'
        OR (
            started_at IS NOT NULL
            AND icloud_status = 'success'
            AND peachvault_status = 'success'
            AND failure_code IS NULL
        )
    )
);

CREATE UNIQUE INDEX master_admin_backup_one_active_request
    ON master_admin_backup_requests ((1))
    WHERE status IN ('pending', 'accepted', 'running');

CREATE INDEX master_admin_backup_request_history
    ON master_admin_backup_requests (requested_at DESC);

CREATE TABLE master_admin_backup_worker_status (
    worker_id TEXT PRIMARY KEY,

    last_seen_at TIMESTAMPTZ NOT NULL,

    worker_status TEXT NOT NULL
        CHECK (worker_status IN ('idle', 'busy')),

    active_request_id UUID
        REFERENCES master_admin_backup_requests(id),

    worker_version TEXT NOT NULL,

    last_message_sequence BIGINT NOT NULL DEFAULT 0
        CHECK (last_message_sequence >= 0),

    CHECK (
        worker_status <> 'idle'
        OR active_request_id IS NULL
    )
);

COMMIT;
