-- AMI-OS Homeostasis Shadow Log & Computation (Section 4.1)
-- Strict LF, no SemVer, no secrets.

CREATE TABLE IF NOT EXISTS vgl.homeostasis_log (
    id              BIGSERIAL PRIMARY KEY,
    tick_seq        BIGINT,
    a_stress        REAL NOT NULL,
    satya_trust     REAL NOT NULL,
    fatigue         REAL NOT NULL,
    kaizen_drive    REAL NOT NULL,
    growth_credit   REAL NOT NULL,
    host_pressure   REAL NOT NULL DEFAULT 0.0,
    shadow_only     BOOLEAN NOT NULL DEFAULT TRUE,
    details         JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_homeostasis_log_created ON vgl.homeostasis_log (created_at DESC);

CREATE OR REPLACE VIEW vgl.v_homeostasis_latest AS
SELECT *
FROM vgl.homeostasis_log
ORDER BY id DESC
LIMIT 1;

CREATE OR REPLACE FUNCTION vgl.clamp_unit_real(p_val DOUBLE PRECISION)
RETURNS REAL
LANGUAGE sql
IMMUTABLE
AS $$
    SELECT CASE
        WHEN p_val IS NULL OR p_val <> p_val OR p_val < 1e-9 THEN 0.0::REAL
        WHEN p_val >= 1.0 THEN 1.0::REAL
        ELSE p_val::REAL
    END;
$$;

CREATE OR REPLACE FUNCTION vgl.compute_homeostasis_shadow(
    p_tick_seq BIGINT DEFAULT NULL,
    p_host_pressure REAL DEFAULT 0.0,
    p_credit_delta DOUBLE PRECISION DEFAULT 0.0
)
RETURNS JSONB
LANGUAGE plpgsql
AS $$
DECLARE
    v_a_prev REAL := 0.0;
    v_f_prev REAL := 0.0;
    v_c_prev REAL := 0.0;
    v_prev_ts TIMESTAMPTZ;
    v_dt_h REAL := 1.0 / 60.0;
    v_e REAL := 0.0;
    v_q REAL := 0.0;
    v_h REAL := vgl.clamp_unit_real(p_host_pressure::DOUBLE PRECISION);
    v_p REAL := 0.0;
    v_daily_usd NUMERIC := 1.0;
    v_used_usd NUMERIC := 0.0;
    v_d REAL := 1.0;
    v_v REAL := 0.0;
    v_ok DOUBLE PRECISION := 0.0;
    v_bad DOUBLE PRECISION := 0.0;
    v_age_h REAL := 0.0;
    v_g REAL := 0.0;
    v_u REAL := 0.0;
    v_idle_h REAL := 0.0;
    v_last_synth TIMESTAMPTZ;
    v_a_stress REAL;
    v_satya_trust REAL;
    v_fatigue REAL;
    v_kaizen_drive REAL;
    v_growth_credit REAL;
    v_beta CONSTANT REAL := 2.0;
    v_details JSONB;
BEGIN
    SELECT a_stress, fatigue, growth_credit, created_at
    INTO v_a_prev, v_f_prev, v_c_prev, v_prev_ts
    FROM vgl.homeostasis_log ORDER BY id DESC LIMIT 1;

    IF v_prev_ts IS NOT NULL THEN
        v_dt_h := GREATEST(1.0 / 3600.0, EXTRACT(EPOCH FROM (now() - v_prev_ts)) / 3600.0);
    END IF;
    v_a_prev := COALESCE(v_a_prev, 0.0);
    v_f_prev := COALESCE(v_f_prev, 0.0);
    v_c_prev := COALESCE(v_c_prev, 0.0);

    SELECT COALESCE(count(*) FILTER (WHERE outcome IN ('FAILED', 'ERROR'))::REAL / NULLIF(count(*), 0), 0.0)
    INTO v_e FROM vgl.tick_journal
    WHERE created_at >= now() - interval '1 hour' AND mode <> 'sleep';

    SELECT COALESCE(count(*) FILTER (WHERE status = 'blocked')::REAL / NULLIF(count(*), 0), 0.0)
    INTO v_q FROM vgl.nodes WHERE kind = 'task';

    SELECT daily_limit INTO v_daily_usd FROM vgl.budget_limits WHERE resource = 'usd';
    SELECT COALESCE(sum(COALESCE(actual, reserved)), 0.0) INTO v_used_usd
    FROM vgl.budget_ledger
    WHERE day_utc = (now() AT TIME ZONE 'UTC')::DATE AND resource = 'usd' AND status IN ('RESERVED', 'SETTLED', 'UNKNOWN');
    v_p := vgl.clamp_unit_real(
        1.0 - LEAST(1.0, GREATEST(0.0, (COALESCE(v_daily_usd, 1.0) - v_used_usd)::DOUBLE PRECISION / NULLIF(0.2 * COALESCE(v_daily_usd, 1.0)::DOUBLE PRECISION, 0.0)))
    );

    v_a_stress := vgl.clamp_unit_real(
        v_a_prev::DOUBLE PRECISION + (1.0 - exp(GREATEST(-50.0, -v_dt_h::DOUBLE PRECISION / 0.25))) * ((1.0 - (1.0 - v_e::DOUBLE PRECISION) * (1.0 - v_q::DOUBLE PRECISION) * (1.0 - v_h::DOUBLE PRECISION) * (1.0 - v_p::DOUBLE PRECISION)) - v_a_prev::DOUBLE PRECISION)
    );

    SELECT COALESCE(count(*) FILTER (WHERE dst.status = 'verified')::REAL / NULLIF(count(*), 0), 1.0)
    INTO v_d FROM vgl.edges e JOIN vgl.nodes dst ON dst.id = e.dst_id
    WHERE e.rel IN ('CALLS_SKILL', 'DEPENDS_ON');

    SELECT
        COALESCE(sum(exp(GREATEST(-50.0, -GREATEST(0.0, EXTRACT(EPOCH FROM (now() - created_at)) / 3600.0) / 48.0))) FILTER (WHERE outcome = 'VERIFIED'), 0.0),
        COALESCE(sum(exp(GREATEST(-50.0, -GREATEST(0.0, EXTRACT(EPOCH FROM (now() - created_at)) / 3600.0) / 48.0))) FILTER (WHERE outcome = 'FAILED'), 0.0),
        COALESCE(EXTRACT(EPOCH FROM (now() - max(created_at) FILTER (WHERE outcome = 'VERIFIED'))) / 3600.0, 0.0)
    INTO v_ok, v_bad, v_age_h
    FROM vgl.tick_journal
    WHERE mode IN ('task', 'drive', 'kaizen');

    SELECT CASE WHEN count(*) = 0 OR v_ok <= 0 THEN 0.0
                ELSE count(*) FILTER (WHERE EXISTS (
                    SELECT 1 FROM vgl.edges e JOIN vgl.nodes ver ON ver.id = e.dst_id
                    WHERE e.src_id = s.id AND e.rel = 'VERIFIED_BY' AND ver.kind = 'verifier'
                ))::REAL / count(*) END
    INTO v_v FROM vgl.nodes s WHERE s.kind = 'skill' AND s.status <> 'archived';

    v_satya_trust := vgl.clamp_unit_real(
        v_d::DOUBLE PRECISION * v_v::DOUBLE PRECISION * ((v_ok + 1.0) / (v_ok + v_bad + 2.0)) * exp(GREATEST(-50.0, -v_age_h::DOUBLE PRECISION / 168.0))
    );

    SELECT COALESCE(count(*) FILTER (WHERE usd_spent > 0 OR wh_spent > 0)::REAL / NULLIF(count(*), 0), 0.0)
    INTO v_g FROM vgl.tick_journal WHERE created_at >= now() - interval '6 hours';

    SELECT COALESCE(count(*) FILTER (WHERE COALESCE((payload->>'reuse_count')::int, 0) = 0)::REAL / NULLIF(count(*), 0), 0.0)
    INTO v_u FROM vgl.nodes
    WHERE kind = 'skill' AND status = 'verified' AND created_at < now() - interval '6 hours';

    v_fatigue := vgl.clamp_unit_real(
        v_f_prev::DOUBLE PRECISION + (1.0 - exp(GREATEST(-50.0, -v_dt_h::DOUBLE PRECISION / 6.0))) * ((v_g::DOUBLE PRECISION + v_u::DOUBLE PRECISION - v_g::DOUBLE PRECISION * v_u::DOUBLE PRECISION) - v_f_prev::DOUBLE PRECISION)
    );

    SELECT COALESCE(max(created_at) FILTER (WHERE usd_spent > 0 OR wh_spent > 0), min(created_at))
    INTO v_last_synth FROM vgl.tick_journal;
    IF v_last_synth IS NOT NULL THEN
        v_idle_h := GREATEST(0.0, EXTRACT(EPOCH FROM (now() - v_last_synth)) / 3600.0);
    END IF;

    v_kaizen_drive := vgl.clamp_unit_real(
        (1.0 - v_a_stress::DOUBLE PRECISION) * (0.05 + 0.95 * v_satya_trust::DOUBLE PRECISION) * (1.0 - exp(GREATEST(-50.0, -v_idle_h::DOUBLE PRECISION / 2.0))) * exp(GREATEST(-50.0, -v_beta::DOUBLE PRECISION * v_fatigue::DOUBLE PRECISION))
    );
    v_growth_credit := vgl.clamp_unit_real(
        v_c_prev::DOUBLE PRECISION + v_kaizen_drive::DOUBLE PRECISION * v_dt_h::DOUBLE PRECISION / 2.0 + COALESCE(p_credit_delta, 0.0)
    );

    v_details := jsonb_build_object(
        'dt_h', v_dt_h, 'e', v_e, 'q', v_q, 'h', v_h, 'p', v_p,
        'd', v_d, 'v', v_v, 'ok_w', round(v_ok::numeric, 3), 'bad_w', round(v_bad::numeric, 3),
        'age_h', v_age_h, 'g', v_g, 'u', v_u, 'idle_h', v_idle_h,
        'beta', v_beta, 'credit_delta', COALESCE(p_credit_delta, 0.0)
    );

    INSERT INTO vgl.homeostasis_log (
        tick_seq, a_stress, satya_trust, fatigue, kaizen_drive,
        growth_credit, host_pressure, shadow_only, details
    ) VALUES (
        p_tick_seq, v_a_stress, v_satya_trust, v_fatigue, v_kaizen_drive,
        v_growth_credit, p_host_pressure, FALSE, v_details
    );

    RETURN jsonb_build_object(
        'tick_seq', p_tick_seq, 'a_stress', v_a_stress, 'satya_trust', v_satya_trust,
        'fatigue', v_fatigue, 'kaizen_drive', v_kaizen_drive, 'growth_credit', v_growth_credit,
        'host_pressure', p_host_pressure, 'shadow_only', FALSE
    );
END;
$$;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'amios') THEN
        GRANT ALL ON SCHEMA vgl, sandbox TO amios;
        GRANT ALL ON ALL TABLES IN SCHEMA vgl TO amios;
        GRANT ALL ON ALL SEQUENCES IN SCHEMA vgl TO amios;
        GRANT ALL ON ALL FUNCTIONS IN SCHEMA vgl TO amios;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'amios_hands') THEN
        GRANT USAGE ON SCHEMA vgl TO amios_hands;
        GRANT SELECT ON vgl.nodes, vgl.edges, vgl.kernel_state, vgl.tick_journal, vgl.budget_limits, vgl.budget_ledger, vgl.v_cockpit, vgl.v_recent_ticks TO amios_hands;
        REVOKE ALL ON vgl.verifier_secrets FROM amios_hands;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'amios_viewer') THEN
        GRANT USAGE ON SCHEMA vgl TO amios_viewer;
        GRANT SELECT ON vgl.v_cockpit, vgl.v_recent_ticks, vgl.v_homeostasis_latest TO amios_viewer;
        REVOKE ALL ON vgl.verifier_secrets FROM amios_viewer;
    END IF;
END $$;
