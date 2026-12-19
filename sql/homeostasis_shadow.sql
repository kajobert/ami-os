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

CREATE OR REPLACE FUNCTION vgl.compute_homeostasis_shadow(
    p_tick_seq BIGINT DEFAULT NULL,
    p_host_pressure REAL DEFAULT 0.0
)
RETURNS JSONB
LANGUAGE plpgsql
AS $$
DECLARE
    v_total_recent INT := 0;
    v_failed_recent INT := 0;
    v_verified_checks INT := 0;
    v_usd_ratio REAL := 0.0;
    v_wh_ratio REAL := 0.0;
    v_a_stress REAL;
    v_satya_trust REAL;
    v_fatigue REAL;
    v_kaizen_drive REAL;
    v_growth_credit REAL;
    v_beta CONSTANT REAL := 2.0;
    v_details JSONB;
BEGIN
    -- Recent tick outcomes (last 20 ticks)
    SELECT
        count(*),
        count(*) FILTER (WHERE outcome IN ('FAILED', 'ERROR', 'BLOCKED'))
    INTO v_total_recent, v_failed_recent
    FROM (
        SELECT outcome FROM vgl.tick_journal ORDER BY tick_seq DESC LIMIT 20
    ) sub;

    -- Independent verified checks count
    SELECT count(*) INTO v_verified_checks
    FROM vgl.nodes
    WHERE kind = 'fact' AND status = 'verified';

    -- Budget utilization ratios today
    SELECT COALESCE(sum(COALESCE(actual, reserved)) / NULLIF((SELECT daily_limit FROM vgl.budget_limits WHERE resource = 'usd'), 0), 0.0)
    INTO v_usd_ratio
    FROM vgl.budget_ledger
    WHERE day_utc = (now() AT TIME ZONE 'UTC')::DATE
      AND resource = 'usd'
      AND status IN ('RESERVED', 'SETTLED', 'UNKNOWN');

    SELECT COALESCE(sum(COALESCE(actual, reserved)) / NULLIF((SELECT daily_limit FROM vgl.budget_limits WHERE resource = 'wh'), 0), 0.0)
    INTO v_wh_ratio
    FROM vgl.budget_ledger
    WHERE day_utc = (now() AT TIME ZONE 'UTC')::DATE
      AND resource = 'wh'
      AND status IN ('RESERVED', 'SETTLED', 'UNKNOWN');

    -- Section 4.1 formulas
    v_a_stress := LEAST(1.0, GREATEST(0.0,
        0.5 * COALESCE(v_failed_recent::REAL / NULLIF(v_total_recent, 0), 0.0)
        + 0.5 * LEAST(1.0, GREATEST(0.0, p_host_pressure))
    ));

    -- satya_trust: v=0 when 0 independent verified checks
    IF v_verified_checks = 0 THEN
        v_satya_trust := 0.0;
    ELSE
        v_satya_trust := LEAST(1.0, GREATEST(0.0,
            1.0 - (v_failed_recent::REAL / GREATEST(v_total_recent, 1))
        ));
    END IF;

    v_fatigue := LEAST(1.0, GREATEST(0.0, GREATEST(v_usd_ratio, v_wh_ratio)));
    v_kaizen_drive := LEAST(1.0, GREATEST(0.0,
        (1.0 - v_fatigue) * power(GREATEST(0.0, 1.0 - v_a_stress), v_beta)
    ));
    v_growth_credit := LEAST(1.0, GREATEST(0.0, v_satya_trust * v_kaizen_drive));

    v_details := jsonb_build_object(
        'total_recent_ticks', v_total_recent,
        'failed_recent_ticks', v_failed_recent,
        'verified_checks', v_verified_checks,
        'usd_ratio', v_usd_ratio,
        'wh_ratio', v_wh_ratio,
        'beta', v_beta
    );

    INSERT INTO vgl.homeostasis_log (
        tick_seq, a_stress, satya_trust, fatigue, kaizen_drive,
        growth_credit, host_pressure, shadow_only, details
    )
    VALUES (
        p_tick_seq, v_a_stress, v_satya_trust, v_fatigue, v_kaizen_drive,
        v_growth_credit, p_host_pressure, TRUE, v_details
    );

    RETURN jsonb_build_object(
        'tick_seq', p_tick_seq,
        'a_stress', v_a_stress,
        'satya_trust', v_satya_trust,
        'fatigue', v_fatigue,
        'kaizen_drive', v_kaizen_drive,
        'growth_credit', v_growth_credit,
        'host_pressure', p_host_pressure,
        'shadow_only', TRUE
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
