-- HGAO v1.0 PostgreSQL Schema
-- Áp dụng delta checkpointing, artifact URI tách biệt, typed HITL gates và LTM có TTL.

CREATE TABLE IF NOT EXISTS workflow_runs (
    run_id          UUID PRIMARY KEY,
    workflow_name   TEXT NOT NULL,
    status          TEXT NOT NULL CHECK (status IN
                    ('PENDING','RUNNING','SUSPENDED','COMPLETED','FAILED','TIMED_OUT')),
    step_count      INT NOT NULL DEFAULT 0,
    tokens_used     INT NOT NULL DEFAULT 0,
    budget_steps    INT NOT NULL,
    budget_tokens   INT NOT NULL,
    idempotency_key TEXT UNIQUE,
    current_node    TEXT,
    resume_ttl_at   TIMESTAMPTZ,
    error_detail    JSONB,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS run_checkpoints (
    id              BIGSERIAL PRIMARY KEY,
    run_id          UUID NOT NULL REFERENCES workflow_runs(run_id) ON DELETE CASCADE,
    seq             INT NOT NULL,
    node_name       TEXT NOT NULL,
    state_patch     JSONB NOT NULL,
    is_snapshot     BOOLEAN NOT NULL DEFAULT FALSE,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (run_id, seq)
);

CREATE TABLE IF NOT EXISTS run_artifacts (
    artifact_id     UUID PRIMARY KEY,
    run_id          UUID NOT NULL REFERENCES workflow_runs(run_id) ON DELETE CASCADE,
    kind            TEXT NOT NULL,
    storage_uri     TEXT NOT NULL,
    sha256          TEXT NOT NULL,
    size_bytes      BIGINT NOT NULL DEFAULT 0,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS action_gates (
    gate_id         UUID PRIMARY KEY,
    run_id          UUID NOT NULL REFERENCES workflow_runs(run_id) ON DELETE CASCADE,
    node_name       TEXT NOT NULL,
    status          TEXT NOT NULL CHECK (status IN ('WAITING','APPROVED','REJECTED','EXPIRED')),
    suspend_payload JSONB NOT NULL,
    resume_payload  JSONB,
    expires_at      TIMESTAMPTZ NOT NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    resolved_at     TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS long_term_memory (
    memory_id       UUID PRIMARY KEY,
    scope_id        TEXT NOT NULL,
    category        TEXT NOT NULL,
    content         TEXT NOT NULL,
    metadata        JSONB NOT NULL DEFAULT '{}'::jsonb,
    expires_at      TIMESTAMPTZ,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_runs_status_updated ON workflow_runs (status, updated_at);
CREATE INDEX IF NOT EXISTS idx_checkpoints_run_seq ON run_checkpoints (run_id, seq DESC);
CREATE INDEX IF NOT EXISTS idx_gates_waiting_exp   ON action_gates (status, expires_at);
CREATE INDEX IF NOT EXISTS idx_ltm_scope           ON long_term_memory (scope_id, category);
