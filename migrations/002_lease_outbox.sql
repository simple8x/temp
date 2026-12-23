-- HGAO v1.1.0 — Lease/heartbeat chống hai worker chạy trùng + transactional outbox.
-- Áp dụng sau 001_init_postgres.sql: psql "$DSN" -f migrations/002_lease_outbox.sql

ALTER TABLE workflow_runs
    ADD COLUMN IF NOT EXISTS lease_owner      TEXT,
    ADD COLUMN IF NOT EXISTS lease_expires_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS heartbeat_at     TIMESTAMPTZ;

CREATE TABLE IF NOT EXISTS run_outbox (
    outbox_id       UUID PRIMARY KEY,
    run_id          UUID NOT NULL REFERENCES workflow_runs(run_id) ON DELETE CASCADE,
    node_name       TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    payload         JSONB NOT NULL DEFAULT '{}'::jsonb,
    status          TEXT NOT NULL DEFAULT 'PENDING'
                    CHECK (status IN ('PENDING','IN_FLIGHT','DONE')),
    attempts        INT NOT NULL DEFAULT 0,
    last_error      TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    claim_token     TEXT,
    UNIQUE (run_id, idempotency_key)
);

ALTER TABLE run_outbox ADD COLUMN IF NOT EXISTS claim_token TEXT;

CREATE INDEX IF NOT EXISTS idx_outbox_status_created ON run_outbox (status, created_at);
CREATE INDEX IF NOT EXISTS idx_runs_lease ON workflow_runs (lease_expires_at);
