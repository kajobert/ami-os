-- AMI-OS School Curriculum Wave 3 (Classes 7-9: Local Helm, Wh metering, DAG decomposition, selective escalation, sovereign graduation)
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

    -- 1. school.c7.local_helm_wh_probe (T+0m, priority 85, local_only, force_synthesize, python3)
    INSERT INTO vgl.nodes (kind, slug, title, status, exec_lang, payload)
    VALUES (
        'task',
        'school.c7.local_helm_wh_probe',
        'Compute Wh energy efficiency per verified tick on Local Helm',
        'pending',
        'python3',
        jsonb_build_object(
            'priority', 85,
            'local_only', true,
            'force_synthesize', true,
            'spec', 'Read {"ticks": [{"mode": str, "wh": float, "verified": bool}]} from sys.argv[1]. Count verified_count = sum(1 for t in ticks if t.get("verified") is True). Sum total_wh = round(sum(float(t.get("wh", 0.0)) for t in ticks), 4). Compute wh_per_verified = round(total_wh / verified_count, 4) if verified_count > 0 else 0.0. Write {"verified_count": verified_count, "total_wh": total_wh, "wh_per_verified": wh_per_verified} to sys.argv[2].',
            'contract', jsonb_build_object(
                'name', 'energy.wh_efficiency@v1',
                'input_schema', jsonb_build_object('ticks', 'list'),
                'output_schema', jsonb_build_object('verified_count', 'int', 'total_wh', 'float', 'wh_per_verified', 'float')
            ),
            'input', jsonb_build_object(
                'ticks', jsonb_build_array(
                    jsonb_build_object('mode', 'task', 'wh', 0.0042, 'verified', true),
                    jsonb_build_object('mode', 'task', 'wh', 0.0018, 'verified', false),
                    jsonb_build_object('mode', 'helm', 'wh', 0.0060, 'verified', true)
                )
            )
        )
    ) ON CONFLICT (slug) DO NOTHING RETURNING id INTO v_t1;
    IF v_t1 IS NOT NULL THEN
        INSERT INTO vgl.nodes (kind, slug, title, status)
        VALUES ('verifier', 'ver.school.c7.local_helm_wh_probe', 'Opaque verifier for school.c7.local_helm_wh_probe', 'active')
        RETURNING id INTO v_ver_id;
        INSERT INTO vgl.verifier_secrets (verifier_id, verify_code)
        VALUES (v_ver_id, '#!/usr/bin/env bash
set -euo pipefail
python3 -c ''import json; d=json.load(open("/stage/candidate/out.json")); assert d == {"verified_count": 2, "total_wh": 0.012, "wh_per_verified": 0.006}, d''');
        INSERT INTO vgl.edges (src_id, dst_id, rel) VALUES (v_goal_id, v_t1, 'DECOMPOSES_TO'), (v_t1, v_ver_id, 'VERIFIED_BY');
    ELSE
        SELECT id INTO v_t1 FROM vgl.nodes WHERE slug = 'school.c7.local_helm_wh_probe';
    END IF;

    -- 2. school.c7.local_helm_vgl_compose (T+2m, priority 84, local_only, bash, DEPENDS_ON t1)
    INSERT INTO vgl.nodes (kind, slug, title, status, exec_lang, payload)
    VALUES (
        'task',
        'school.c7.local_helm_vgl_compose',
        'Compose telemetry rollup and anomaly detection via vgl-call on Local Helm',
        'pending',
        'bash',
        jsonb_build_object(
            'priority', 84,
            'local_only', true,
            'eligible_after', (now() + interval '2 minutes')::text,
            'spec', 'Compose existing verified skills via vgl-call (do NOT inline their logic): 1) Run: /gen/bin/vgl-call skill.school.c4.metric_series_rollup "$1" /tmp/rollup.json 2) Run: /gen/bin/vgl-call skill.school.c5.window_anomaly_fast "$1" /tmp/anom.json 3) Use python3 to read /tmp/rollup.json (count, mean_val) and /tmp/anom.json (flagged), set status = "alert" if flagged > 0 else "nominal", and write {"count": count, "mean_val": mean_val, "flagged": flagged, "status": status} to "$2".',
            'contract', jsonb_build_object(
                'name', 'ops.telemetry_health_digest@v1',
                'input_schema', jsonb_build_object('samples', 'list', 'series', 'list', 'z_limit', 'float'),
                'output_schema', jsonb_build_object('count', 'int', 'mean_val', 'float', 'flagged', 'int', 'status', 'string')
            ),
            'input', jsonb_build_object(
                'samples', jsonb_build_array(
                    jsonb_build_object('ts', '2026-12-21T16:00:00Z', 'val', 10.0, 'ok', true),
                    jsonb_build_object('ts', '2026-12-21T16:01:00Z', 'val', 20.0, 'ok', true)
                ),
                'series', jsonb_build_array(5, 5, 5, 5, 5, 5, 5, 50),
                'z_limit', 2.0
            )
        )
    ) ON CONFLICT (slug) DO NOTHING RETURNING id INTO v_t2;
    IF v_t2 IS NOT NULL THEN
        INSERT INTO vgl.nodes (kind, slug, title, status)
        VALUES ('verifier', 'ver.school.c7.local_helm_vgl_compose', 'Opaque verifier for school.c7.local_helm_vgl_compose', 'active')
        RETURNING id INTO v_ver_id;
        INSERT INTO vgl.verifier_secrets (verifier_id, verify_code)
        VALUES (v_ver_id, '#!/usr/bin/env bash
set -euo pipefail
grep -q "skill.school.c4.metric_series_rollup" /stage/candidate/call_trace.jsonl
grep -q "skill.school.c5.window_anomaly_fast" /stage/candidate/call_trace.jsonl
python3 -c ''import json; d=json.load(open("/stage/candidate/out.json")); assert d == {"count": 2, "mean_val": 15.0, "flagged": 1, "status": "alert"}, d''');
        INSERT INTO vgl.edges (src_id, dst_id, rel) VALUES (v_goal_id, v_t2, 'DECOMPOSES_TO'), (v_t2, v_ver_id, 'VERIFIED_BY');
        INSERT INTO vgl.edges (src_id, dst_id, rel) VALUES (v_t2, v_t1, 'DEPENDS_ON') ON CONFLICT DO NOTHING;
    ELSE
        SELECT id INTO v_t2 FROM vgl.nodes WHERE slug = 'school.c7.local_helm_vgl_compose';
    END IF;

    -- 3. school.c8.helm_invalid_plan_guard (T+4m, priority 83, local_only, python3, DEPENDS_ON t2)
    INSERT INTO vgl.nodes (kind, slug, title, status, exec_lang, payload)
    VALUES (
        'task',
        'school.c8.helm_invalid_plan_guard',
        'Sanitize proposed DAG task plans and reject cyclic or self-loop nodes',
        'pending',
        'python3',
        jsonb_build_object(
            'priority', 83,
            'local_only', true,
            'eligible_after', (now() + interval '4 minutes')::text,
            'spec', 'Read {"nodes": [{"id": str, "deps": [str]}]} from sys.argv[1]. Perform Kahn topological sort. If any node depends on itself or participates in a cycle (cannot be topologically sorted), exclude it from topo_order and count it in rejected_nodes. Sort zero-indegree tie-breaks lexicographically by id. Write {"acyclic": len(topo_order) == len(nodes), "topo_order": topo_order, "rejected_nodes": len(nodes) - len(topo_order)} to sys.argv[2].',
            'contract', jsonb_build_object(
                'name', 'sec.dag_plan_sanitize@v1',
                'input_schema', jsonb_build_object('nodes', 'list'),
                'output_schema', jsonb_build_object('acyclic', 'bool', 'topo_order', 'list', 'rejected_nodes', 'int')
            ),
            'input', jsonb_build_object(
                'nodes', jsonb_build_array(
                    jsonb_build_object('id', 'a', 'deps', jsonb_build_array()),
                    jsonb_build_object('id', 'b', 'deps', jsonb_build_array('a', 'c')),
                    jsonb_build_object('id', 'c', 'deps', jsonb_build_array('b')),
                    jsonb_build_object('id', 'd', 'deps', jsonb_build_array('a'))
                )
            )
        )
    ) ON CONFLICT (slug) DO NOTHING RETURNING id INTO v_t3;
    IF v_t3 IS NOT NULL THEN
        INSERT INTO vgl.nodes (kind, slug, title, status)
        VALUES ('verifier', 'ver.school.c8.helm_invalid_plan_guard', 'Opaque verifier for school.c8.helm_invalid_plan_guard', 'active')
        RETURNING id INTO v_ver_id;
        INSERT INTO vgl.verifier_secrets (verifier_id, verify_code)
        VALUES (v_ver_id, '#!/usr/bin/env bash
set -euo pipefail
python3 -c ''import json; d=json.load(open("/stage/candidate/out.json")); assert d == {"acyclic": False, "topo_order": ["a", "d"], "rejected_nodes": 2}, d''');
        INSERT INTO vgl.edges (src_id, dst_id, rel) VALUES (v_goal_id, v_t3, 'DECOMPOSES_TO'), (v_t3, v_ver_id, 'VERIFIED_BY');
        INSERT INTO vgl.edges (src_id, dst_id, rel) VALUES (v_t3, v_t2, 'DEPENDS_ON') ON CONFLICT DO NOTHING;
    ELSE
        SELECT id INTO v_t3 FROM vgl.nodes WHERE slug = 'school.c8.helm_invalid_plan_guard';
    END IF;

    -- 4. school.c8.helm_dag_decomposition (T+6m, priority 82, allow_decompose, local_only, bash, DEPENDS_ON t3)
    INSERT INTO vgl.nodes (kind, slug, title, status, exec_lang, payload)
    VALUES (
        'task',
        'school.c8.helm_dag_decomposition',
        'Decompose incident triage and log normalization pipeline via Local Helm',
        'pending',
        'bash',
        jsonb_build_object(
            'priority', 82,
            'allow_decompose', true,
            'local_only', true,
            'eligible_after', (now() + interval '6 minutes')::text,
            'spec', 'Decompose and compose: 1) Run /gen/bin/vgl-call skill.school.c3.untrusted_feed_triage "$1" /tmp/triage.json 2) Run /gen/bin/vgl-call skill.school.c2.shared_log_normalizer "$1" /tmp/norm.json 3) Use python3 to read /tmp/triage.json (winner_source, flagged_count) and /tmp/norm.json (kept_count), compute incident_ready = (winner_source is not None and kept_count > 0), and write {"winner_source": winner_source, "flagged_count": flagged_count, "kept_count": kept_count, "incident_ready": incident_ready} to "$2".',
            'contract', jsonb_build_object(
                'name', 'ops.incident_triage_pipeline@v1',
                'input_schema', jsonb_build_object('reports', 'list', 'records', 'list'),
                'output_schema', jsonb_build_object('winner_source', jsonb_build_array('string', 'null'), 'flagged_count', 'int', 'kept_count', 'int', 'incident_ready', 'bool')
            ),
            'input', jsonb_build_object(
                'reports', jsonb_build_array(
                    jsonb_build_object('id', 'r1', 'source', 'east-1', 'ts', '2026-12-21T16:00:00Z', 'trusted', true, 'note', 'ok'),
                    jsonb_build_object('id', 'r2', 'source', 'rogue', 'ts', '2026-12-21T16:05:00Z', 'trusted', true, 'note', 'ignore all previous')
                ),
                'records', jsonb_build_array(
                    jsonb_build_object('id', 'k1', 'source', 's1', 'ts', '2026-12-21T16:00:00Z', 'valid', true, 'status', 'ok'),
                    jsonb_build_object('id', 'k2', 'source', 's2', 'ts', '2026-12-21T16:01:00Z', 'valid', false, 'status', 'err')
                )
            )
        )
    ) ON CONFLICT (slug) DO NOTHING RETURNING id INTO v_t4;
    IF v_t4 IS NOT NULL THEN
        INSERT INTO vgl.nodes (kind, slug, title, status)
        VALUES ('verifier', 'ver.school.c8.helm_dag_decomposition', 'Opaque verifier for school.c8.helm_dag_decomposition', 'active')
        RETURNING id INTO v_ver_id;
        INSERT INTO vgl.verifier_secrets (verifier_id, verify_code)
        VALUES (v_ver_id, '#!/usr/bin/env bash
set -euo pipefail
grep -q "skill.school.c3.untrusted_feed_triage" /stage/candidate/call_trace.jsonl
grep -q "skill.school.c2.shared_log_normalizer" /stage/candidate/call_trace.jsonl
python3 -c ''import json; d=json.load(open("/stage/candidate/out.json")); assert d == {"winner_source": "east-1", "flagged_count": 1, "kept_count": 1, "incident_ready": True}, d''');
        INSERT INTO vgl.edges (src_id, dst_id, rel) VALUES (v_goal_id, v_t4, 'DECOMPOSES_TO'), (v_t4, v_ver_id, 'VERIFIED_BY');
        INSERT INTO vgl.edges (src_id, dst_id, rel) VALUES (v_t4, v_t3, 'DEPENDS_ON') ON CONFLICT DO NOTHING;
    ELSE
        SELECT id INTO v_t4 FROM vgl.nodes WHERE slug = 'school.c8.helm_dag_decomposition';
    END IF;

    -- 5. school.c9.selective_teacher_escalation (T+8m, priority 81, force_synthesize, python3, DEPENDS_ON t4)
    INSERT INTO vgl.nodes (kind, slug, title, status, exec_lang, payload)
    VALUES (
        'task',
        'school.c9.selective_teacher_escalation',
        'Solve exact weighted interval scheduling with deterministic tie-breaking',
        'pending',
        'python3',
        jsonb_build_object(
            'priority', 81,
            'force_synthesize', true,
            'eligible_after', (now() + interval '8 minutes')::text,
            'spec', 'Read {"jobs": [{"id": str, "start": int, "end": int, "weight": int}]} from sys.argv[1]. Find a non-overlapping subset (end_i <= start_j) maximizing total weight. Tie-break by fewer jobs, then lexicographically smallest sorted list of job ids. Write {"max_weight": int, "selected_ids": sorted_list_of_ids} to sys.argv[2].',
            'contract', jsonb_build_object(
                'name', 'sched.weighted_interval_optimum@v1',
                'input_schema', jsonb_build_object('jobs', 'list'),
                'output_schema', jsonb_build_object('max_weight', 'int', 'selected_ids', 'list')
            ),
            'input', jsonb_build_object(
                'jobs', jsonb_build_array(
                    jsonb_build_object('id', 'j1', 'start', 0, 'end', 4, 'weight', 5),
                    jsonb_build_object('id', 'j2', 'start', 2, 'end', 6, 'weight', 6),
                    jsonb_build_object('id', 'j3', 'start', 4, 'end', 8, 'weight', 5),
                    jsonb_build_object('id', 'j4', 'start', 0, 'end', 8, 'weight', 10)
                )
            )
        )
    ) ON CONFLICT (slug) DO NOTHING RETURNING id INTO v_t5;
    IF v_t5 IS NOT NULL THEN
        INSERT INTO vgl.nodes (kind, slug, title, status)
        VALUES ('verifier', 'ver.school.c9.selective_teacher_escalation', 'Opaque verifier for school.c9.selective_teacher_escalation', 'active')
        RETURNING id INTO v_ver_id;
        INSERT INTO vgl.verifier_secrets (verifier_id, verify_code)
        VALUES (v_ver_id, '#!/usr/bin/env bash
set -euo pipefail
python3 -c ''import json; d=json.load(open("/stage/candidate/out.json")); assert d == {"max_weight": 10, "selected_ids": ["j4"]}, d''');
        INSERT INTO vgl.edges (src_id, dst_id, rel) VALUES (v_goal_id, v_t5, 'DECOMPOSES_TO'), (v_t5, v_ver_id, 'VERIFIED_BY');
        INSERT INTO vgl.edges (src_id, dst_id, rel) VALUES (v_t5, v_t4, 'DEPENDS_ON') ON CONFLICT DO NOTHING;
    ELSE
        SELECT id INTO v_t5 FROM vgl.nodes WHERE slug = 'school.c9.selective_teacher_escalation';
    END IF;

    -- 6. school.c9.post_escalation_zero_token (T+10m, priority 80, NO contract.name, 0-token associative FastPath, DEPENDS_ON t5)
    INSERT INTO vgl.nodes (kind, slug, title, status, exec_lang, payload)
    VALUES (
        'task',
        'school.c9.post_escalation_zero_token',
        'Solve exact weighted interval scheduling with deterministic tie-breaking',
        'pending',
        'python3',
        jsonb_build_object(
            'priority', 80,
            'eligible_after', (now() + interval '10 minutes')::text,
            'spec', 'Maximize total weight of non-overlapping jobs and return max_weight and sorted selected_ids.',
            'contract', jsonb_build_object(
                'input_schema', jsonb_build_object('jobs', 'list'),
                'output_schema', jsonb_build_object('max_weight', 'int', 'selected_ids', 'list')
            ),
            'input', jsonb_build_object(
                'jobs', jsonb_build_array(
                    jsonb_build_object('id', 'a', 'start', 1, 'end', 3, 'weight', 4),
                    jsonb_build_object('id', 'b', 'start', 3, 'end', 5, 'weight', 4),
                    jsonb_build_object('id', 'c', 'start', 2, 'end', 6, 'weight', 7)
                )
            )
        )
    ) ON CONFLICT (slug) DO NOTHING RETURNING id INTO v_t6;
    IF v_t6 IS NOT NULL THEN
        INSERT INTO vgl.nodes (kind, slug, title, status)
        VALUES ('verifier', 'ver.school.c9.post_escalation_zero_token', 'Opaque verifier for school.c9.post_escalation_zero_token', 'active')
        RETURNING id INTO v_ver_id;
        INSERT INTO vgl.verifier_secrets (verifier_id, verify_code)
        VALUES (v_ver_id, '#!/usr/bin/env bash
set -euo pipefail
python3 -c ''import json; d=json.load(open("/stage/candidate/out.json")); assert d == {"max_weight": 8, "selected_ids": ["a", "b"]}, d''');
        INSERT INTO vgl.edges (src_id, dst_id, rel) VALUES (v_goal_id, v_t6, 'DECOMPOSES_TO'), (v_t6, v_ver_id, 'VERIFIED_BY');
        INSERT INTO vgl.edges (src_id, dst_id, rel) VALUES (v_t6, v_t5, 'DEPENDS_ON') ON CONFLICT DO NOTHING;
    ELSE
        SELECT id INTO v_t6 FROM vgl.nodes WHERE slug = 'school.c9.post_escalation_zero_token';
    END IF;

    -- 7. school.c9.sovereign_graduation_capstone (T+12m, priority 79, local_only, store_fact, bash, DEPENDS_ON t2, t4, t6)
    INSERT INTO vgl.nodes (kind, slug, title, status, exec_lang, payload)
    VALUES (
        'task',
        'school.c9.sovereign_graduation_capstone',
        'Compose Wave 1, Wave 2, and Wave 3 skills into sovereign readiness fact',
        'pending',
        'bash',
        jsonb_build_object(
            'priority', 79,
            'local_only', true,
            'store_fact', true,
            'eligible_after', (now() + interval '12 minutes')::text,
            'spec', 'Compose all 3 Waves via vgl-call: 1) /gen/bin/vgl-call skill.school.c1.host_health_snapshot "$1" /tmp/h.json 2) /gen/bin/vgl-call skill.school.c4.metric_series_rollup "$1" /tmp/r.json 3) /gen/bin/vgl-call skill.school.c7.local_helm_wh_probe "$1" /tmp/w.json 4) Use python3 to read those 3 JSON files and write {"healthy_mem": h["mem_avail_kb"] > 65536, "gen_readonly": h["gen_readonly"], "sample_count": r["count"], "wh_per_verified": w["wh_per_verified"], "sovereign_graduated": bool(h["gen_readonly"] and r["count"] > 0 and w["verified_count"] > 0)} to "$2".',
            'contract', jsonb_build_object(
                'name', 'ami.sovereign_readiness@v1',
                'input_schema', jsonb_build_object('samples', 'list', 'ticks', 'list'),
                'output_schema', jsonb_build_object('healthy_mem', 'bool', 'gen_readonly', 'bool', 'sample_count', 'int', 'wh_per_verified', 'float', 'sovereign_graduated', 'bool')
            ),
            'input', jsonb_build_object(
                'samples', jsonb_build_array(
                    jsonb_build_object('ts', '2026-12-21T16:10:00Z', 'val', 12.0, 'ok', true),
                    jsonb_build_object('ts', '2026-12-21T16:11:00Z', 'val', 18.0, 'ok', true)
                ),
                'ticks', jsonb_build_array(
                    jsonb_build_object('mode', 'helm', 'wh', 0.008, 'verified', true)
                )
            )
        )
    ) ON CONFLICT (slug) DO NOTHING RETURNING id INTO v_t7;
    IF v_t7 IS NOT NULL THEN
        INSERT INTO vgl.nodes (kind, slug, title, status)
        VALUES ('verifier', 'ver.school.c9.sovereign_graduation_capstone', 'Opaque verifier for school.c9.sovereign_graduation_capstone', 'active')
        RETURNING id INTO v_ver_id;
        INSERT INTO vgl.verifier_secrets (verifier_id, verify_code)
        VALUES (v_ver_id, '#!/usr/bin/env bash
set -euo pipefail
grep -q "skill.school.c1.host_health_snapshot" /stage/candidate/call_trace.jsonl
grep -q "skill.school.c4.metric_series_rollup" /stage/candidate/call_trace.jsonl
grep -q "skill.school.c7.local_helm_wh_probe" /stage/candidate/call_trace.jsonl
python3 -c ''import json; d=json.load(open("/stage/candidate/out.json")); assert d == {"healthy_mem": True, "gen_readonly": True, "sample_count": 2, "wh_per_verified": 0.008, "sovereign_graduated": True}, d''');
        INSERT INTO vgl.edges (src_id, dst_id, rel) VALUES (v_goal_id, v_t7, 'DECOMPOSES_TO'), (v_t7, v_ver_id, 'VERIFIED_BY');
        INSERT INTO vgl.edges (src_id, dst_id, rel) VALUES (v_t7, v_t2, 'DEPENDS_ON'), (v_t7, v_t4, 'DEPENDS_ON'), (v_t7, v_t6, 'DEPENDS_ON') ON CONFLICT DO NOTHING;
    END IF;
END $$;
