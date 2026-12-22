-- AMI-OS Clean Genesis Schema (VGL + Budget + Kernel State + Tick Journal)
-- Strict LF, no SemVer, no secrets.

CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pgcrypto;

CREATE SCHEMA IF NOT EXISTS vgl;
CREATE SCHEMA IF NOT EXISTS sandbox;

-- 1. Core Graph Nodes
CREATE TABLE vgl.nodes (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    kind            TEXT NOT NULL CHECK (kind IN (
                        'goal', 'task', 'skill', 'verifier', 'fact',
                        'episode', 'decision', 'artifact', 'homeostasis'
                    )),
    slug            TEXT UNIQUE,
    title           TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'active' CHECK (status IN (
                        'active', 'pending', 'running', 'verified',
                        'failed', 'archived', 'blocked'
                    )),
    code            TEXT,
    exec_lang       TEXT CHECK (exec_lang IS NULL OR exec_lang IN ('bash', 'python3', 'sql')),
    payload         JSONB NOT NULL DEFAULT '{}'::jsonb,
    embedding       vector(369),
    weight          REAL NOT NULL DEFAULT 1.0,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_used_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT chk_verifier_code_opaque CHECK (
        kind <> 'verifier' OR code IS NULL
    )
);

CREATE INDEX idx_nodes_kind_status ON vgl.nodes (kind, status);
CREATE INDEX idx_nodes_slug ON vgl.nodes (slug) WHERE slug IS NOT NULL;
CREATE INDEX idx_nodes_payload_gin ON vgl.nodes USING gin (payload);
CREATE INDEX idx_nodes_embedding_hnsw ON vgl.nodes USING hnsw (embedding vector_cosine_ops);

-- 2. Opaque Verifier Secrets (never exposed to Hands / candidate prompts)
CREATE TABLE vgl.verifier_secrets (
    verifier_id     UUID PRIMARY KEY REFERENCES vgl.nodes(id) ON DELETE CASCADE,
    verify_code     TEXT NOT NULL CHECK (char_length(verify_code) BETWEEN 1 AND 4000),
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

REVOKE ALL ON vgl.verifier_secrets FROM PUBLIC;

-- 3. Core Graph Edges
CREATE TABLE vgl.edges (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    src_id          UUID NOT NULL REFERENCES vgl.nodes(id) ON DELETE CASCADE,
    dst_id          UUID NOT NULL REFERENCES vgl.nodes(id) ON DELETE CASCADE,
    rel             TEXT NOT NULL CHECK (rel IN (
                        'DECOMPOSES_TO', 'VERIFIED_BY', 'SOLVED_BY',
                        'CALLS_SKILL', 'DEPENDS_ON', 'PRODUCED',
                        'CAUSED', 'REFERS_TO'
                    )),
    weight          REAL NOT NULL DEFAULT 1.0,
    metadata        JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_used_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (src_id, dst_id, rel)
);

CREATE INDEX idx_edges_src_rel ON vgl.edges (src_id, rel);
CREATE INDEX idx_edges_dst_rel ON vgl.edges (dst_id, rel);

-- 4. Graph Mutation Audit Log (append-only, even during REWIND)
CREATE TABLE vgl.graph_mutations (
    seq             BIGSERIAL PRIMARY KEY,
    tick_seq        BIGINT,
    table_name      TEXT NOT NULL,
    op              TEXT NOT NULL CHECK (op IN ('INSERT', 'UPDATE', 'DELETE')),
    row_id          UUID NOT NULL,
    old_data        JSONB,
    new_data        JSONB,
    is_rewind       BOOLEAN NOT NULL DEFAULT false,
    mutated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE OR REPLACE FUNCTION vgl.audit_graph_mutation()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $$
DECLARE
    v_tick BIGINT;
    v_rewind BOOLEAN;
BEGIN
    v_tick := NULLIF(current_setting('vgl.current_tick_seq', true), '')::BIGINT;
    v_rewind := COALESCE(current_setting('vgl.allow_rewind', true) = 'on', false);

    IF TG_OP = 'INSERT' THEN
        INSERT INTO vgl.graph_mutations (tick_seq, table_name, op, row_id, old_data, new_data, is_rewind)
        VALUES (v_tick, TG_TABLE_NAME, 'INSERT', NEW.id, NULL, to_jsonb(NEW), v_rewind);
        RETURN NEW;
    ELSIF TG_OP = 'UPDATE' THEN
        INSERT INTO vgl.graph_mutations (tick_seq, table_name, op, row_id, old_data, new_data, is_rewind)
        VALUES (v_tick, TG_TABLE_NAME, 'UPDATE', NEW.id, to_jsonb(OLD), to_jsonb(NEW), v_rewind);
        RETURN NEW;
    ELSIF TG_OP = 'DELETE' THEN
        INSERT INTO vgl.graph_mutations (tick_seq, table_name, op, row_id, old_data, new_data, is_rewind)
        VALUES (v_tick, TG_TABLE_NAME, 'DELETE', OLD.id, to_jsonb(OLD), NULL, v_rewind);
        RETURN OLD;
    END IF;
    RETURN NULL;
END;
$$;

CREATE TRIGGER trg_audit_nodes
    AFTER INSERT OR UPDATE OR DELETE ON vgl.nodes
    FOR EACH ROW EXECUTE FUNCTION vgl.audit_graph_mutation();

CREATE TRIGGER trg_audit_edges
    AFTER INSERT OR UPDATE OR DELETE ON vgl.edges
    FOR EACH ROW EXECUTE FUNCTION vgl.audit_graph_mutation();

-- 5. Protect verified/archived skill code/slug/exec_lang from silent overwrite
CREATE OR REPLACE FUNCTION vgl.prevent_verified_skill_overwrite()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $$
BEGIN
    IF current_setting('vgl.allow_rewind', true) = 'on' THEN
        RETURN NEW;
    END IF;

    IF OLD.kind = 'skill' AND OLD.status IN ('verified', 'archived') THEN
        IF NEW.code IS DISTINCT FROM OLD.code
           OR NEW.slug IS DISTINCT FROM OLD.slug
           OR NEW.exec_lang IS DISTINCT FROM OLD.exec_lang THEN
            RAISE EXCEPTION 'Cannot overwrite code/slug/exec_lang of % skill % without vgl.allow_rewind=on',
                OLD.status, OLD.id;
        END IF;
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_prevent_verified_skill_overwrite
    BEFORE UPDATE ON vgl.nodes
    FOR EACH ROW EXECUTE FUNCTION vgl.prevent_verified_skill_overwrite();

-- 6. Protect last VERIFIED_BY edge on tasks/skills
CREATE OR REPLACE FUNCTION vgl.protect_last_verifier_edge()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $$
DECLARE
    v_remaining INT;
    v_src UUID;
BEGIN
    IF current_setting('vgl.allow_rewind', true) = 'on' THEN
        RETURN NULL;
    END IF;

    v_src := OLD.src_id;
    IF OLD.rel = 'VERIFIED_BY' THEN
        IF TG_OP = 'UPDATE' AND NEW.rel = 'VERIFIED_BY' AND NEW.src_id = OLD.src_id THEN
            RETURN NULL;
        END IF;

        IF EXISTS (SELECT 1 FROM vgl.nodes WHERE id = v_src AND kind IN ('task', 'skill') AND status <> 'archived') THEN
            SELECT count(*) INTO v_remaining
            FROM vgl.edges
            WHERE src_id = v_src AND rel = 'VERIFIED_BY';

            IF v_remaining = 0 THEN
                RAISE EXCEPTION 'Cannot remove last VERIFIED_BY edge for active node %', v_src;
            END IF;
        END IF;
    END IF;
    RETURN NULL;
END;
$$;

CREATE CONSTRAINT TRIGGER trg_protect_last_verifier_edge
    AFTER DELETE OR UPDATE ON vgl.edges
    DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW EXECUTE FUNCTION vgl.protect_last_verifier_edge();

-- 7. Budget Limits & Ledger
CREATE TABLE vgl.budget_limits (
    resource        TEXT PRIMARY KEY CHECK (resource IN ('usd', 'wh')),
    daily_limit     NUMERIC(12, 6) NOT NULL,
    per_tick_limit  NUMERIC(12, 6) NOT NULL,
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

INSERT INTO vgl.budget_limits (resource, daily_limit, per_tick_limit) VALUES
    ('usd', 1.000000, 0.250000),
    ('wh',  50.000000, 15.000000)
ON CONFLICT (resource) DO NOTHING;

CREATE TABLE vgl.budget_ledger (
    request_id      TEXT PRIMARY KEY,
    tick_seq        BIGINT,
    day_utc         DATE NOT NULL DEFAULT (now() AT TIME ZONE 'UTC')::DATE,
    scope           TEXT NOT NULL DEFAULT 'tick',
    resource        TEXT NOT NULL REFERENCES vgl.budget_limits(resource),
    reserved        NUMERIC(12, 6) NOT NULL DEFAULT 0,
    actual          NUMERIC(12, 6),
    tokens_in       INT DEFAULT 0,
    tokens_out      INT DEFAULT 0,
    status          TEXT NOT NULL CHECK (status IN ('RESERVED', 'SETTLED', 'CANCELLED', 'UNKNOWN')),
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    settled_at      TIMESTAMPTZ
);

CREATE INDEX idx_budget_ledger_day_res ON vgl.budget_ledger (day_utc, resource, status);

-- 8. Kernel State (singleton)
CREATE TABLE vgl.kernel_state (
    id                          INT PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    genesis_date                DATE NOT NULL DEFAULT DATE '2026-12-19',
    boot_epoch                  BIGINT NOT NULL DEFAULT 1,
    git_sha                     TEXT NOT NULL DEFAULT 'unknown',
    active_generation_hash      TEXT,
    thermal_throttled           BOOLEAN NOT NULL DEFAULT false,
    active_mode                 TEXT NOT NULL DEFAULT 'boot' CHECK (active_mode IN (
                                    'boot', 'task', 'drive', 'dream', 'kaizen', 'sleep',
                                    'decision_blocked', 'budget_halted', 'thermal_paused'
                                )),
    last_tick_at                TIMESTAMPTZ,
    next_wake_after             TIMESTAMPTZ,
    last_gc_at                  TIMESTAMPTZ,
    last_dream_at               TIMESTAMPTZ,
    last_kaizen_at              TIMESTAMPTZ,
    consecutive_decision_errors INT NOT NULL DEFAULT 0,
    updated_at                  TIMESTAMPTZ NOT NULL DEFAULT now()
);

INSERT INTO vgl.kernel_state (id) VALUES (1) ON CONFLICT (id) DO NOTHING;

-- 9. Tick Journal (append-only)
CREATE TABLE vgl.tick_journal (
    tick_seq        BIGSERIAL PRIMARY KEY,
    mode            TEXT NOT NULL,
    task_id         UUID REFERENCES vgl.nodes(id),
    skill_id        UUID REFERENCES vgl.nodes(id),
    outcome         TEXT NOT NULL,
    summary         TEXT,
    duration_ms     INT,
    usd_spent       NUMERIC(12, 6) DEFAULT 0,
    wh_spent        NUMERIC(12, 6) DEFAULT 0,
    metadata        JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX idx_tick_journal_created ON vgl.tick_journal (created_at DESC);
