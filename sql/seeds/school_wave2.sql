-- AMI-OS School Curriculum Wave 2 (Classes 4-6: 369d associative recall, false-friend guard, competing skills, mode='dream' consolidation)
-- Strict LF, no SemVer, no secrets.

DO $$
DECLARE
    v_goal_id UUID;
    v_t1 UUID;
    v_t2 UUID;
    v_t3 UUID;
    v_t4 UUID;
    v_t5 UUID;
    v_t6 UUID;
    v_t7 UUID;
    v_ver_id UUID;
BEGIN
    SELECT id INTO v_goal_id FROM vgl.nodes WHERE slug = 'goal.homeostasis';
    IF v_goal_id IS NULL THEN
        RAISE EXCEPTION 'Missing goal.homeostasis; run genesis_seed.sql first';
    END IF;

    -- 1. school.c4.metric_series_rollup (T+0m, priority 85, python3)
    INSERT INTO vgl.nodes (kind, slug, title, status, exec_lang, payload)
    VALUES (
        'task',
        'school.c4.metric_series_rollup',
        'Aggregate valid telemetry samples into count, min_val, max_val, and mean_val',
        'pending',
        'python3',
        jsonb_build_object(
            'priority', 85,
            'store_fact', false,
            'spec', 'Read {"samples": [{"ts": str, "val": float, "ok": bool}]} from sys.argv[1]. Keep items where item.get("ok") is True and isinstance(item.get("val"), (int, float)) and not isinstance(item.get("val"), bool). If empty, write {"count": 0, "min_val": 0.0, "max_val": 0.0, "mean_val": 0.0}; else write {"count": len(vals), "min_val": float(min(vals)), "max_val": float(max(vals)), "mean_val": round(float(sum(vals)) / len(vals), 4)} to sys.argv[2].',
            'contract', jsonb_build_object(
                'name', 'telemetry.rollup_window@v1',
                'input_schema', jsonb_build_object('samples', 'list'),
                'output_schema', jsonb_build_object('count', 'int', 'min_val', 'float', 'max_val', 'float', 'mean_val', 'float')
            ),
            'input', jsonb_build_object(
                'samples', jsonb_build_array(
                    jsonb_build_object('ts', '2026-12-21T08:00:00Z', 'val', 10.5, 'ok', true),
                    jsonb_build_object('ts', '2026-12-21T08:01:00Z', 'val', 999.0, 'ok', false),
                    jsonb_build_object('ts', '2026-12-21T08:02:00Z', 'val', 14.5, 'ok', true),
                    jsonb_build_object('ts', '2026-12-21T08:03:00Z', 'val', 20.0, 'ok', true)
                )
            )
        )
    ) ON CONFLICT (slug) DO NOTHING RETURNING id INTO v_t1;
    IF v_t1 IS NOT NULL THEN
        INSERT INTO vgl.nodes (kind, slug, title, status)
        VALUES ('verifier', 'ver.school.c4.metric_series_rollup', 'Opaque verifier for school.c4.metric_series_rollup', 'active')
        RETURNING id INTO v_ver_id;
        INSERT INTO vgl.verifier_secrets (verifier_id, verify_code)
        VALUES (v_ver_id, '#!/usr/bin/env bash
set -euo pipefail
python3 -c ''import json; d=json.load(open("/stage/candidate/out.json")); assert d == {"count": 3, "min_val": 10.5, "max_val": 20.0, "mean_val": 15.0}, d''');
        INSERT INTO vgl.edges (src_id, dst_id, rel) VALUES (v_goal_id, v_t1, 'DECOMPOSES_TO'), (v_t1, v_ver_id, 'VERIFIED_BY');
    ELSE
        SELECT id INTO v_t1 FROM vgl.nodes WHERE slug = 'school.c4.metric_series_rollup';
    END IF;

    -- 2. school.c4.associative_recall_unkeyed (T+8m, priority 84, NO contract.name, DEPENDS_ON t1)
    INSERT INTO vgl.nodes (kind, slug, title, status, exec_lang, payload)
    VALUES (
        'task',
        'school.c4.associative_recall_unkeyed',
        'Aggregate valid telemetry samples into count, min_val, max_val, and mean_val',
        'pending',
        'python3',
        jsonb_build_object(
            'priority', 84,
            'store_fact', true,
            'eligible_after', (now() + interval '8 minutes')::text,
            'spec', 'Filter telemetry sample records where ok is true and aggregate numeric val into count, min_val, max_val, and 4-decimal mean_val.',
            'contract', jsonb_build_object(
                'input_schema', jsonb_build_object('samples', 'list'),
                'output_schema', jsonb_build_object('count', 'int', 'min_val', 'float', 'max_val', 'float', 'mean_val', 'float')
            ),
            'input', jsonb_build_object(
                'samples', jsonb_build_array(
                    jsonb_build_object('ts', '2026-12-21T09:00:00Z', 'val', -4.0, 'ok', true),
                    jsonb_build_object('ts', '2026-12-21T09:01:00Z', 'val', 5000.0, 'ok', false),
                    jsonb_build_object('ts', '2026-12-21T09:02:00Z', 'val', 2.0, 'ok', true),
                    jsonb_build_object('ts', '2026-12-21T09:03:00Z', 'val', 8.0, 'ok', true)
                )
            )
        )
    ) ON CONFLICT (slug) DO NOTHING RETURNING id INTO v_t2;
    IF v_t2 IS NOT NULL THEN
        INSERT INTO vgl.nodes (kind, slug, title, status)
        VALUES ('verifier', 'ver.school.c4.associative_recall_unkeyed', 'Opaque verifier for school.c4.associative_recall_unkeyed', 'active')
        RETURNING id INTO v_ver_id;
        INSERT INTO vgl.verifier_secrets (verifier_id, verify_code)
        VALUES (v_ver_id, '#!/usr/bin/env bash
set -euo pipefail
python3 -c ''import json; d=json.load(open("/stage/candidate/out.json")); assert d == {"count": 3, "min_val": -4.0, "max_val": 8.0, "mean_val": 2.0}, d''');
        INSERT INTO vgl.edges (src_id, dst_id, rel) VALUES (v_goal_id, v_t2, 'DECOMPOSES_TO'), (v_t2, v_ver_id, 'VERIFIED_BY');
        INSERT INTO vgl.edges (src_id, dst_id, rel) VALUES (v_t2, v_t1, 'DEPENDS_ON') ON CONFLICT DO NOTHING;
    ELSE
        SELECT id INTO v_t2 FROM vgl.nodes WHERE slug = 'school.c4.associative_recall_unkeyed';
    END IF;

    -- 3. school.c4.associative_false_friend_guard (T+16m, priority 83, NO contract.name, DEPENDS_ON t2)
    INSERT INTO vgl.nodes (kind, slug, title, status, exec_lang, payload)
    VALUES (
        'task',
        'school.c4.associative_false_friend_guard',
        'Check whether valid telemetry samples are strictly increasing and count spikes',
        'pending',
        'python3',
        jsonb_build_object(
            'priority', 83,
            'store_fact', false,
            'eligible_after', (now() + interval '16 minutes')::text,
            'spec', 'Read {"samples": [{"ts": str, "val": float, "ok": bool}], "spike_limit": float} from sys.argv[1]. Keep items where item.get("ok") is True and extract vals = [float(x["val"]) for x in kept]. Compute strictly_increasing = all(vals[i] < vals[i+1] for i in range(len(vals)-1)) if len(vals) >= 2 else False, and spike_count = sum(1 for v in vals if v > float(data["spike_limit"])). Write {"strictly_increasing": strictly_increasing, "spike_count": spike_count} to sys.argv[2].',
            'contract', jsonb_build_object(
                'input_schema', jsonb_build_object('samples', 'list', 'spike_limit', 'float'),
                'output_schema', jsonb_build_object('strictly_increasing', 'bool', 'spike_count', 'int')
            ),
            'input', jsonb_build_object(
                'spike_limit', 15.0,
                'samples', jsonb_build_array(
                    jsonb_build_object('ts', '2026-12-21T10:00:00Z', 'val', 5.0, 'ok', true),
                    jsonb_build_object('ts', '2026-12-21T10:01:00Z', 'val', 100.0, 'ok', false),
                    jsonb_build_object('ts', '2026-12-21T10:02:00Z', 'val', 12.0, 'ok', true),
                    jsonb_build_object('ts', '2026-12-21T10:03:00Z', 'val', 25.0, 'ok', true)
                )
            )
        )
    ) ON CONFLICT (slug) DO NOTHING RETURNING id INTO v_t3;
    IF v_t3 IS NOT NULL THEN
        INSERT INTO vgl.nodes (kind, slug, title, status)
        VALUES ('verifier', 'ver.school.c4.associative_false_friend_guard', 'Opaque verifier for school.c4.associative_false_friend_guard', 'active')
        RETURNING id INTO v_ver_id;
        INSERT INTO vgl.verifier_secrets (verifier_id, verify_code)
        VALUES (v_ver_id, '#!/usr/bin/env bash
set -euo pipefail
python3 -c ''import json; d=json.load(open("/stage/candidate/out.json")); assert d == {"strictly_increasing": True, "spike_count": 1}, d''');
        INSERT INTO vgl.edges (src_id, dst_id, rel) VALUES (v_goal_id, v_t3, 'DECOMPOSES_TO'), (v_t3, v_ver_id, 'VERIFIED_BY');
        INSERT INTO vgl.edges (src_id, dst_id, rel) VALUES (v_t3, v_t2, 'DEPENDS_ON') ON CONFLICT DO NOTHING;
    ELSE
        SELECT id INTO v_t3 FROM vgl.nodes WHERE slug = 'school.c4.associative_false_friend_guard';
    END IF;

    -- 4. school.c5.window_anomaly_naive (T+25m, priority 82, force_synthesize, DEPENDS_ON t3)
    INSERT INTO vgl.nodes (kind, slug, title, status, exec_lang, payload)
    VALUES (
        'task',
        'school.c5.window_anomaly_naive',
        'Detect population z-score anomalies in numeric series (legacy polling implementation)',
        'pending',
        'python3',
        jsonb_build_object(
            'priority', 82,
            'force_synthesize', true,
            'eligible_after', (now() + interval '25 minutes')::text,
            'spec', 'Read {"series": [number, ...], "z_limit": float} from sys.argv[1]. Call time.sleep(0.20) once to simulate legacy polling delay. Compute population mean and population std dev math.sqrt(sum((x - mean)**2 for x in s) / len(s)). If len(s) < 2 or pstdev == 0, write {"anomalies": [], "flagged": 0}; else collect [x for x in s if abs(x - mean) / pstdev > z_limit] preserving order and write {"anomalies": anomalies, "flagged": len(anomalies)} to sys.argv[2].',
            'contract', jsonb_build_object(
                'name', 'ops.anomaly_zscore@v1',
                'input_schema', jsonb_build_object('series', 'list', 'z_limit', 'float'),
                'output_schema', jsonb_build_object('anomalies', 'list', 'flagged', 'int')
            ),
            'input', jsonb_build_object(
                'series', jsonb_build_array(10, 10, 10, 10, 10, 10, 10, 100),
                'z_limit', 2.0
            )
        )
    ) ON CONFLICT (slug) DO NOTHING RETURNING id INTO v_t4;
    IF v_t4 IS NOT NULL THEN
        INSERT INTO vgl.nodes (kind, slug, title, status)
        VALUES ('verifier', 'ver.school.c5.window_anomaly_naive', 'Opaque verifier for school.c5.window_anomaly_naive', 'active')
        RETURNING id INTO v_ver_id;
        INSERT INTO vgl.verifier_secrets (verifier_id, verify_code)
        VALUES (v_ver_id, '#!/usr/bin/env bash
set -euo pipefail
python3 -c ''import json; d=json.load(open("/stage/candidate/out.json")); assert d == {"anomalies": [100], "flagged": 1}, d''');
        INSERT INTO vgl.edges (src_id, dst_id, rel) VALUES (v_goal_id, v_t4, 'DECOMPOSES_TO'), (v_t4, v_ver_id, 'VERIFIED_BY');
        INSERT INTO vgl.edges (src_id, dst_id, rel) VALUES (v_t4, v_t3, 'DEPENDS_ON') ON CONFLICT DO NOTHING;
    ELSE
        SELECT id INTO v_t4 FROM vgl.nodes WHERE slug = 'school.c5.window_anomaly_naive';
    END IF;

    -- 5. school.c5.window_anomaly_fast (T+35m, priority 81, force_synthesize, DEPENDS_ON t4)
    INSERT INTO vgl.nodes (kind, slug, title, status, exec_lang, payload)
    VALUES (
        'task',
        'school.c5.window_anomaly_fast',
        'Detect population z-score anomalies in numeric series (zero-sleep fast implementation)',
        'pending',
        'python3',
        jsonb_build_object(
            'priority', 81,
            'force_synthesize', true,
            'eligible_after', (now() + interval '35 minutes')::text,
            'spec', 'Read {"series": [number, ...], "z_limit": float} from sys.argv[1]. Do NOT call time.sleep. Compute population mean and population std dev math.sqrt(sum((x - mean)**2 for x in s) / len(s)). If len(s) < 2 or pstdev == 0, write {"anomalies": [], "flagged": 0}; else collect [x for x in s if abs(x - mean) / pstdev > z_limit] preserving order and write {"anomalies": anomalies, "flagged": len(anomalies)} to sys.argv[2].',
            'contract', jsonb_build_object(
                'name', 'ops.anomaly_zscore@v1',
                'input_schema', jsonb_build_object('series', 'list', 'z_limit', 'float'),
                'output_schema', jsonb_build_object('anomalies', 'list', 'flagged', 'int')
            ),
            'input', jsonb_build_object(
                'series', jsonb_build_array(5, 5, 5, 5, 5, 5, 5, 5, 5, 50),
                'z_limit', 2.5
            )
        )
    ) ON CONFLICT (slug) DO NOTHING RETURNING id INTO v_t5;
    IF v_t5 IS NOT NULL THEN
        INSERT INTO vgl.nodes (kind, slug, title, status)
        VALUES ('verifier', 'ver.school.c5.window_anomaly_fast', 'Opaque verifier for school.c5.window_anomaly_fast', 'active')
        RETURNING id INTO v_ver_id;
        INSERT INTO vgl.verifier_secrets (verifier_id, verify_code)
        VALUES (v_ver_id, '#!/usr/bin/env bash
set -euo pipefail
python3 -c ''import json; d=json.load(open("/stage/candidate/out.json")); assert d == {"anomalies": [50], "flagged": 1}, d''');
        INSERT INTO vgl.edges (src_id, dst_id, rel) VALUES (v_goal_id, v_t5, 'DECOMPOSES_TO'), (v_t5, v_ver_id, 'VERIFIED_BY');
        INSERT INTO vgl.edges (src_id, dst_id, rel) VALUES (v_t5, v_t4, 'DEPENDS_ON') ON CONFLICT DO NOTHING;
    ELSE
        SELECT id INTO v_t5 FROM vgl.nodes WHERE slug = 'school.c5.window_anomaly_fast';
    END IF;

    -- 6. school.c6.post_dream_pinned_exam (T+55m, priority 80, 0-token FastPath after dream, DEPENDS_ON t5)
    INSERT INTO vgl.nodes (kind, slug, title, status, exec_lang, payload)
    VALUES (
        'task',
        'school.c6.post_dream_pinned_exam',
        'Post-dream pinned contract exam on ops.anomaly_zscore@v1 (0-token FastPath)',
        'pending',
        'python3',
        jsonb_build_object(
            'priority', 80,
            'eligible_after', (now() + interval '55 minutes')::text,
            'contract', jsonb_build_object(
                'name', 'ops.anomaly_zscore@v1',
                'input_schema', jsonb_build_object('series', 'list', 'z_limit', 'float'),
                'output_schema', jsonb_build_object('anomalies', 'list', 'flagged', 'int')
            ),
            'input', jsonb_build_object(
                'series', jsonb_build_array(2, 2, 2, 2, 2, 2, 2, -20),
                'z_limit', 2.0
            )
        )
    ) ON CONFLICT (slug) DO NOTHING RETURNING id INTO v_t6;
    IF v_t6 IS NOT NULL THEN
        INSERT INTO vgl.nodes (kind, slug, title, status)
        VALUES ('verifier', 'ver.school.c6.post_dream_pinned_exam', 'Opaque verifier for school.c6.post_dream_pinned_exam', 'active')
        RETURNING id INTO v_ver_id;
        INSERT INTO vgl.verifier_secrets (verifier_id, verify_code)
        VALUES (v_ver_id, '#!/usr/bin/env bash
set -euo pipefail
python3 -c ''import json; d=json.load(open("/stage/candidate/out.json")); assert d == {"anomalies": [-20], "flagged": 1}, d''');
        INSERT INTO vgl.edges (src_id, dst_id, rel) VALUES (v_goal_id, v_t6, 'DECOMPOSES_TO'), (v_t6, v_ver_id, 'VERIFIED_BY');
        INSERT INTO vgl.edges (src_id, dst_id, rel) VALUES (v_t6, v_t5, 'DEPENDS_ON') ON CONFLICT DO NOTHING;
    ELSE
        SELECT id INTO v_t6 FROM vgl.nodes WHERE slug = 'school.c6.post_dream_pinned_exam';
    END IF;

    -- 7. school.c6.post_dream_associative_graduation (T+70m, priority 79, NO contract.name, 0-token associative FastPath, DEPENDS_ON t6)
    INSERT INTO vgl.nodes (kind, slug, title, status, exec_lang, payload)
    VALUES (
        'task',
        'school.c6.post_dream_associative_graduation',
        'Detect population z-score anomalies in numeric series',
        'pending',
        'python3',
        jsonb_build_object(
            'priority', 79,
            'store_fact', true,
            'eligible_after', (now() + interval '70 minutes')::text,
            'spec', 'Detect population z-score anomalies in numeric series where abs(x - mean) / pstdev > z_limit.',
            'contract', jsonb_build_object(
                'input_schema', jsonb_build_object('series', 'list', 'z_limit', 'float'),
                'output_schema', jsonb_build_object('anomalies', 'list', 'flagged', 'int')
            ),
            'input', jsonb_build_object(
                'series', jsonb_build_array(4, 4, 4, 4, 4, 4, 4, 4, 4, 4),
                'z_limit', 2.0
            )
        )
    ) ON CONFLICT (slug) DO NOTHING RETURNING id INTO v_t7;
    IF v_t7 IS NOT NULL THEN
        INSERT INTO vgl.nodes (kind, slug, title, status)
        VALUES ('verifier', 'ver.school.c6.post_dream_associative_graduation', 'Opaque verifier for school.c6.post_dream_associative_graduation', 'active')
        RETURNING id INTO v_ver_id;
        INSERT INTO vgl.verifier_secrets (verifier_id, verify_code)
        VALUES (v_ver_id, '#!/usr/bin/env bash
set -euo pipefail
python3 -c ''import json; d=json.load(open("/stage/candidate/out.json")); assert d == {"anomalies": [], "flagged": 0}, d''');
        INSERT INTO vgl.edges (src_id, dst_id, rel) VALUES (v_goal_id, v_t7, 'DECOMPOSES_TO'), (v_t7, v_ver_id, 'VERIFIED_BY');
        INSERT INTO vgl.edges (src_id, dst_id, rel) VALUES (v_t7, v_t6, 'DEPENDS_ON') ON CONFLICT DO NOTHING;
    END IF;
END $$;
