-- AMI-OS SQL Functions & Views
-- Strict LF, no SemVer, no secrets.

CREATE OR REPLACE FUNCTION vgl.apply_selection_pressure(
    p_half_life_hours REAL DEFAULT 72.0,
    p_archive_threshold REAL DEFAULT 0.05
)
RETURNS JSONB
LANGUAGE plpgsql
AS $$
DECLARE
    v_last_gc TIMESTAMPTZ;
    v_now TIMESTAMPTZ := now();
    v_decayed INT := 0;
    v_decayed_nodes INT := 0;
    v_archived INT := 0;
    v_lambda REAL;
BEGIN
    SELECT last_gc_at INTO v_last_gc FROM vgl.kernel_state WHERE id = 1;
    v_last_gc := COALESCE(v_last_gc, v_now - interval '1 hour');
    v_lambda := ln(2.0) / GREATEST(p_half_life_hours, 1.0);

    -- Decay edges only for Δt since GREATEST(last_used_at, v_last_gc)
    WITH updated AS (
        UPDATE vgl.edges e
        SET weight = GREATEST(
            0.001::REAL,
            (e.weight::DOUBLE PRECISION * exp(GREATEST(-50.0, -v_lambda::DOUBLE PRECISION * EXTRACT(EPOCH FROM (v_now - GREATEST(e.last_used_at, v_last_gc)))::DOUBLE PRECISION / 3600.0)))::REAL
        )
        WHERE GREATEST(e.last_used_at, v_last_gc) < v_now
        RETURNING 1
    )
    SELECT count(*) INTO v_decayed FROM updated;

    -- Decay unused non-pinned skill/fact/episode node weights
    WITH n_updated AS (
        UPDATE vgl.nodes n
        SET weight = GREATEST(
            0.001::REAL,
            (n.weight::DOUBLE PRECISION * exp(GREATEST(-50.0, -v_lambda::DOUBLE PRECISION * EXTRACT(EPOCH FROM (v_now - GREATEST(n.last_used_at, v_last_gc)))::DOUBLE PRECISION / 3600.0)))::REAL
        )
        WHERE n.kind IN ('skill', 'fact', 'episode')
          AND n.status IN ('active', 'verified')
          AND COALESCE((n.payload->>'reuse_count')::int, 0) = 0
          AND COALESCE((n.payload->>'pinned')::boolean, false) = false
          AND GREATEST(n.last_used_at, v_last_gc) < v_now
        RETURNING 1
    )
    SELECT count(*) INTO v_decayed_nodes FROM n_updated;

    -- Archive low-weight skills/facts/episodes unless protected by active callers or open tasks
    WITH protected AS (
        SELECT DISTINCT e.dst_id AS node_id
        FROM vgl.edges e
        JOIN vgl.nodes src ON src.id = e.src_id
        WHERE (
            (e.rel = 'CALLS_SKILL' AND src.status <> 'archived')
            OR (e.rel = 'DEPENDS_ON' AND src.status IN ('active', 'pending', 'running', 'failed', 'blocked'))
            OR (e.rel = 'SOLVED_BY' AND src.kind = 'task' AND src.status IN ('pending', 'running', 'failed', 'blocked'))
        )
    ),
    archived AS (
        UPDATE vgl.nodes n
        SET status = 'archived',
            updated_at = v_now
        WHERE n.kind IN ('skill', 'fact', 'episode')
          AND n.status IN ('active', 'verified')
          AND n.weight < p_archive_threshold
          AND n.id NOT IN (SELECT node_id FROM protected)
          AND COALESCE((n.payload->>'pinned')::boolean, false) = false
        RETURNING 1
    )
    SELECT count(*) INTO v_archived FROM archived;

    UPDATE vgl.kernel_state SET last_gc_at = v_now, updated_at = v_now WHERE id = 1;

    RETURN jsonb_build_object(
        'decayed_edges', v_decayed,
        'decayed_nodes', v_decayed_nodes,
        'archived_nodes', v_archived,
        'gc_at', v_now
    );
END;
$$;

CREATE OR REPLACE FUNCTION vgl.rewind_to_tick(target_seq BIGINT)
RETURNS JSONB
LANGUAGE plpgsql
AS $$
DECLARE
    v_rewind_tick BIGINT;
    v_rec RECORD;
    v_applied INT := 0;
BEGIN
    IF NOT EXISTS (SELECT 1 FROM vgl.tick_journal WHERE tick_seq = target_seq) THEN
        RAISE EXCEPTION 'Target tick_seq % does not exist in tick_journal', target_seq;
    END IF;

    -- Append-only forward REWIND tick in tick_journal
    INSERT INTO vgl.tick_journal (mode, outcome, summary, metadata)
    VALUES (
        'rewind',
        'REWIND',
        format('Compensating rewind to tick_seq %s', target_seq),
        jsonb_build_object('target_tick_seq', target_seq)
    )
    RETURNING tick_seq INTO v_rewind_tick;

    PERFORM set_config('vgl.allow_rewind', 'on', true);
    PERFORM set_config('vgl.current_tick_seq', v_rewind_tick::TEXT, true);

    -- Apply compensating mutations in reverse order for mutations after target_seq
    FOR v_rec IN
        SELECT seq, table_name, op, row_id, old_data, new_data
        FROM vgl.graph_mutations
        WHERE tick_seq > target_seq
          AND is_rewind = false
        ORDER BY seq DESC
    LOOP
        IF v_rec.table_name = 'nodes' THEN
            IF v_rec.op = 'INSERT' THEN
                DELETE FROM vgl.nodes WHERE id = v_rec.row_id;
            ELSIF v_rec.op = 'UPDATE' THEN
                UPDATE vgl.nodes SET
                    kind = v_rec.old_data->>'kind',
                    slug = v_rec.old_data->>'slug',
                    title = v_rec.old_data->>'title',
                    status = v_rec.old_data->>'status',
                    code = v_rec.old_data->>'code',
                    exec_lang = v_rec.old_data->>'exec_lang',
                    payload = COALESCE(v_rec.old_data->'payload', '{}'::jsonb),
                    weight = COALESCE((v_rec.old_data->>'weight')::REAL, 1.0),
                    updated_at = now()
                WHERE id = v_rec.row_id;
            ELSIF v_rec.op = 'DELETE' THEN
                INSERT INTO vgl.nodes (id, kind, slug, title, status, code, exec_lang, payload, weight)
                VALUES (
                    v_rec.row_id,
                    v_rec.old_data->>'kind',
                    v_rec.old_data->>'slug',
                    v_rec.old_data->>'title',
                    v_rec.old_data->>'status',
                    v_rec.old_data->>'code',
                    v_rec.old_data->>'exec_lang',
                    COALESCE(v_rec.old_data->'payload', '{}'::jsonb),
                    COALESCE((v_rec.old_data->>'weight')::REAL, 1.0)
                )
                ON CONFLICT (id) DO NOTHING;
            END IF;
            v_applied := v_applied + 1;
        ELSIF v_rec.table_name = 'edges' THEN
            IF v_rec.op = 'INSERT' THEN
                DELETE FROM vgl.edges WHERE id = v_rec.row_id;
            ELSIF v_rec.op = 'UPDATE' THEN
                UPDATE vgl.edges SET
                    weight = COALESCE((v_rec.old_data->>'weight')::REAL, 1.0),
                    metadata = COALESCE(v_rec.old_data->'metadata', '{}'::jsonb)
                WHERE id = v_rec.row_id;
            ELSIF v_rec.op = 'DELETE' THEN
                INSERT INTO vgl.edges (id, src_id, dst_id, rel, weight, metadata)
                VALUES (
                    v_rec.row_id,
                    (v_rec.old_data->>'src_id')::UUID,
                    (v_rec.old_data->>'dst_id')::UUID,
                    v_rec.old_data->>'rel',
                    COALESCE((v_rec.old_data->>'weight')::REAL, 1.0),
                    COALESCE(v_rec.old_data->'metadata', '{}'::jsonb)
                )
                ON CONFLICT (id) DO NOTHING;
            END IF;
            v_applied := v_applied + 1;
        END IF;
    END LOOP;

    PERFORM set_config('vgl.allow_rewind', 'off', true);

    RETURN jsonb_build_object(
        'rewind_tick_seq', v_rewind_tick,
        'target_tick_seq', target_seq,
        'compensated_mutations', v_applied
    );
END;
$$;

CREATE OR REPLACE VIEW vgl.v_cockpit AS
SELECT
    current_database() AS db_name,
    ks.genesis_date,
    ((now() AT TIME ZONE 'UTC')::DATE - ks.genesis_date) + 1 AS day_n,
    ks.boot_epoch,
    ks.git_sha,
    ks.active_generation_hash,
    ks.active_mode,
    ks.thermal_throttled,
    ks.last_tick_at,
    ks.next_wake_after,
    ks.consecutive_decision_errors,
    COALESCE((SELECT max(tick_seq) FROM vgl.tick_journal), 0) AS latest_tick_seq,
    (SELECT count(*) FROM vgl.nodes WHERE kind = 'task' AND status = 'pending') AS pending_tasks,
    (SELECT count(*) FROM vgl.nodes WHERE kind = 'skill' AND status = 'verified') AS verified_skills,
    COALESCE((
        SELECT sum(COALESCE(actual, reserved))
        FROM vgl.budget_ledger
        WHERE day_utc = (now() AT TIME ZONE 'UTC')::DATE
          AND resource = 'usd'
          AND status IN ('RESERVED', 'SETTLED', 'UNKNOWN')
    ), 0)::NUMERIC(12,6) AS usd_today,
    COALESCE((
        SELECT sum(COALESCE(actual, reserved))
        FROM vgl.budget_ledger
        WHERE day_utc = (now() AT TIME ZONE 'UTC')::DATE
          AND resource = 'wh'
          AND status IN ('RESERVED', 'SETTLED', 'UNKNOWN')
    ), 0)::NUMERIC(12,6) AS wh_today
FROM vgl.kernel_state ks
WHERE ks.id = 1;

CREATE OR REPLACE VIEW vgl.v_recent_ticks AS
SELECT
    tj.tick_seq,
    tj.mode,
    tj.outcome,
    tj.summary,
    tj.duration_ms,
    tj.usd_spent,
    tj.wh_spent,
    tj.created_at,
    ks.genesis_date,
    ((tj.created_at AT TIME ZONE 'UTC')::DATE - ks.genesis_date) + 1 AS day_n,
    ks.git_sha
FROM vgl.tick_journal tj
CROSS JOIN vgl.kernel_state ks
WHERE ks.id = 1
ORDER BY tj.tick_seq DESC
LIMIT 50;
