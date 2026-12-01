CREATE SCHEMA IF NOT EXISTS meta;
CREATE SCHEMA IF NOT EXISTS bronze;
CREATE SCHEMA IF NOT EXISTS silver;
CREATE SCHEMA IF NOT EXISTS gold;

-- ==========================================
-- META: Lineage, Observability, Governance
-- ==========================================
CREATE TABLE IF NOT EXISTS meta.pipeline_runs (
    run_id TEXT PRIMARY KEY,
    started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    finished_at TIMESTAMPTZ,
    status TEXT NOT NULL,
    stage_summary JSONB NOT NULL DEFAULT '{}'::jsonb
);

CREATE TABLE IF NOT EXISTS meta.lineage_events (
    event_id SERIAL PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES meta.pipeline_runs(run_id),
    source_layer TEXT NOT NULL,
    target_layer TEXT NOT NULL,
    source_object TEXT NOT NULL,
    target_object TEXT NOT NULL,
    rows_read INTEGER NOT NULL DEFAULT 0,
    rows_written INTEGER NOT NULL DEFAULT 0,
    rows_rejected INTEGER NOT NULL DEFAULT 0,
    executed_by TEXT NOT NULL,
    executed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    notes TEXT
);

CREATE TABLE IF NOT EXISTS meta.column_metadata (
    table_name TEXT NOT NULL,
    column_name TEXT NOT NULL,
    data_type TEXT NOT NULL,
    pii_tag TEXT NOT NULL DEFAULT 'NONE',
    sensitivity TEXT NOT NULL DEFAULT 'INTERNAL',
    domain_tag TEXT NOT NULL DEFAULT 'GENERAL',
    tagged_by TEXT NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (table_name, column_name)
);

CREATE TABLE IF NOT EXISTS meta.agent_proposals (
    proposal_id SERIAL PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES meta.pipeline_runs(run_id),
    agent_name TEXT NOT NULL,
    proposal_type TEXT NOT NULL,
    summary TEXT NOT NULL,
    payload JSONB NOT NULL,
    status TEXT NOT NULL DEFAULT 'PENDING',
    approved_by TEXT,
    tokens_used INTEGER NOT NULL DEFAULT 0,
    estimated_cost_usd NUMERIC(10, 6) NOT NULL DEFAULT 0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS meta.semantic_cache (
    cache_key TEXT PRIMARY KEY,
    task_type TEXT NOT NULL,
    input_text TEXT NOT NULL,
    output_json JSONB NOT NULL,
    model TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- ==========================================
-- BRONZE: Schema-on-Read Raw Landing
-- ==========================================
CREATE TABLE IF NOT EXISTS bronze.raw_tickets (
    id SERIAL PRIMARY KEY,
    ticket_id TEXT,
    created_at TEXT,
    resolved_at TEXT,
    category TEXT,
    priority TEXT,
    status TEXT,
    building TEXT,
    description TEXT,
    submitted_by TEXT,
    assigned_to TEXT,
    resolution_notes TEXT,
    cost TEXT,
    sla_hours TEXT,
    source_file TEXT NOT NULL,
    source_row_num INTEGER NOT NULL,
    ingested_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    row_hash TEXT NOT NULL UNIQUE
);

-- ==========================================
-- SILVER: Cleansed, Typed, Enriched
-- ==========================================
CREATE TABLE IF NOT EXISTS silver.tickets (
    ticket_id TEXT PRIMARY KEY,
    created_at TIMESTAMPTZ,
    resolved_at TIMESTAMPTZ,
    resolution_hours NUMERIC(10, 2),
    raw_category TEXT,
    canonical_category TEXT NOT NULL,
    priority TEXT NOT NULL,
    status TEXT NOT NULL,
    building TEXT,
    is_valid_building BOOLEAN NOT NULL DEFAULT TRUE,
    description TEXT,
    submitted_by TEXT,
    assigned_to TEXT,
    resolution_notes TEXT,
    cost_usd NUMERIC(12, 2),
    sla_hours INTEGER,
    sla_met BOOLEAN,
    urgency_signal TEXT,
    root_cause_tag TEXT,
    is_duplicate_note BOOLEAN NOT NULL DEFAULT FALSE,
    quality_flags TEXT[] NOT NULL DEFAULT '{}',
    bronze_row_hash TEXT NOT NULL,
    silver_loaded_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS silver.tickets_quarantine (
    quarantine_id SERIAL PRIMARY KEY,
    bronze_row_hash TEXT NOT NULL,
    ticket_id TEXT,
    quarantine_reason TEXT NOT NULL,
    raw_payload JSONB NOT NULL,
    quarantined_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (bronze_row_hash, quarantine_reason)
);
