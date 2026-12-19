-- AMI-OS Genesis Seed (excluded from SLOC)
-- goal.homeostasis + Boot-10 tasks (3-zone sandbox, vgl-call, typed contracts, opaque verifiers)
-- + seed.bench.latest_full_backup (backup.find_latest_full@v1)

DO $$
DECLARE
    v_goal_id UUID;
    v_task_id UUID;
    v_ver_id  UUID;
BEGIN
    -- Root Homeostasis Goal
    INSERT INTO vgl.nodes (kind, slug, title, status, payload)
    VALUES (
        'goal',
        'goal.homeostasis',
        'Maintain autonomous homeostasis, verified skill growth, and strict budget/thermal safety',
        'active',
        '{"priority": 100, "pinned": true}'::jsonb
    )
    ON CONFLICT (slug) DO UPDATE SET title = EXCLUDED.title
    RETURNING id INTO v_goal_id;

    -- Boot-10 Task 1: Environment & 3-zone sandbox probe
    INSERT INTO vgl.nodes (kind, slug, title, status, payload)
    VALUES (
        'task', 'boot.01.sandbox_probe',
        'Verify 3-zone sandbox (/gen/bin RO, /stage RW, /data noexec)',
        'pending',
        '{"priority": 90, "spec": "Verify /gen/bin is read-only, /stage/candidate is writable, and /data exists; write JSON {gen_ro: true, stage_rw: true, data_noexec: true} to $2.", "contract": {"name": "sandbox.probe@v1", "input_schema": {}, "output_schema": {"gen_ro": "bool", "stage_rw": "bool", "data_noexec": "bool"}}}'::jsonb
    ) ON CONFLICT (slug) DO NOTHING RETURNING id INTO v_task_id;
    IF v_task_id IS NOT NULL THEN
        INSERT INTO vgl.nodes (kind, slug, title, status) VALUES ('verifier', 'ver.boot.01', 'Opaque verifier for boot.01', 'active') RETURNING id INTO v_ver_id;
        INSERT INTO vgl.verifier_secrets (verifier_id, verify_code) VALUES (v_ver_id, '#!/usr/bin/env bash
set -euo pipefail
python3 -c "import json; d=json.load(open(\"/stage/candidate/out.json\")); assert d.get(\"gen_ro\") is True and d.get(\"stage_rw\") is True"');
        INSERT INTO vgl.edges (src_id, dst_id, rel) VALUES (v_goal_id, v_task_id, 'DECOMPOSES_TO'), (v_task_id, v_ver_id, 'VERIFIED_BY');
    END IF;

    -- Boot-10 Task 2: vgl-call depth & trace check
    INSERT INTO vgl.nodes (kind, slug, title, status, payload)
    VALUES (
        'task', 'boot.02.vgl_call_check',
        'Verify /gen/bin/vgl-call dispatcher and AMI_CALL_DEPTH guard',
        'pending',
        '{"priority": 88, "spec": "Check that /gen/bin/vgl-call is executable and write JSON {vgl_call_ok: true} to $2.", "contract": {"name": "vgl.call_check@v1", "input_schema": {}, "output_schema": {"vgl_call_ok": "bool"}}}'::jsonb
    ) ON CONFLICT (slug) DO NOTHING RETURNING id INTO v_task_id;
    IF v_task_id IS NOT NULL THEN
        INSERT INTO vgl.nodes (kind, slug, title, status) VALUES ('verifier', 'ver.boot.02', 'Opaque verifier for boot.02', 'active') RETURNING id INTO v_ver_id;
        INSERT INTO vgl.verifier_secrets (verifier_id, verify_code) VALUES (v_ver_id, '#!/usr/bin/env bash
set -euo pipefail
test -x /gen/bin/vgl-call && python3 -c "import json; d=json.load(open(\"/stage/candidate/out.json\")); assert d.get(\"vgl_call_ok\") is True"');
        INSERT INTO vgl.edges (src_id, dst_id, rel) VALUES (v_goal_id, v_task_id, 'DECOMPOSES_TO'), (v_task_id, v_ver_id, 'VERIFIED_BY');
    END IF;

    -- Boot-10 Task 3: Disk & /data inventory
    INSERT INTO vgl.nodes (kind, slug, title, status, payload)
    VALUES (
        'task', 'boot.03.data_inventory',
        'Inventory /data directory and report free bytes',
        'pending',
        '{"priority": 86, "contract": {"name": "fs.data_inventory@v1", "input_schema": {}, "output_schema": {"free_bytes": "int"}}}'::jsonb
    ) ON CONFLICT (slug) DO NOTHING RETURNING id INTO v_task_id;
    IF v_task_id IS NOT NULL THEN
        INSERT INTO vgl.nodes (kind, slug, title, status) VALUES ('verifier', 'ver.boot.03', 'Opaque verifier for boot.03', 'active') RETURNING id INTO v_ver_id;
        INSERT INTO vgl.verifier_secrets (verifier_id, verify_code) VALUES (v_ver_id, '#!/usr/bin/env bash
set -euo pipefail
python3 -c "import json; d=json.load(open(\"/stage/candidate/out.json\")); assert isinstance(d[\"free_bytes\"], int) and d[\"free_bytes\"] >= 0"');
        INSERT INTO vgl.edges (src_id, dst_id, rel) VALUES (v_goal_id, v_task_id, 'DECOMPOSES_TO'), (v_task_id, v_ver_id, 'VERIFIED_BY');
    END IF;

    -- Boot-10 Task 4..10 (compact parameterized boot tasks)
    FOR i IN 4..10 LOOP
        INSERT INTO vgl.nodes (kind, slug, title, status, payload)
        VALUES (
            'task',
            format('boot.%s.check', lpad(i::text, 2, '0')),
            format('Boot-%s baseline health & contract check', lpad(i::text, 2, '0')),
            'pending',
            jsonb_build_object(
                'priority', 85 - i,
                'contract', jsonb_build_object(
                    'name', format('boot.check_%s@v1', lpad(i::text, 2, '0')),
                    'input_schema', '{}'::jsonb,
                    'output_schema', '{"ok": "bool"}'::jsonb
                )
            )
        ) ON CONFLICT (slug) DO NOTHING RETURNING id INTO v_task_id;
        IF v_task_id IS NOT NULL THEN
            INSERT INTO vgl.nodes (kind, slug, title, status)
            VALUES ('verifier', format('ver.boot.%s', lpad(i::text, 2, '0')), format('Opaque verifier for boot.%s', lpad(i::text, 2, '0')), 'active')
            RETURNING id INTO v_ver_id;
            INSERT INTO vgl.verifier_secrets (verifier_id, verify_code)
            VALUES (v_ver_id, '#!/usr/bin/env bash
set -euo pipefail
python3 -c "import json; d=json.load(open(\"/stage/candidate/out.json\")); assert d.get(\"ok\") is True"');
            INSERT INTO vgl.edges (src_id, dst_id, rel) VALUES (v_goal_id, v_task_id, 'DECOMPOSES_TO'), (v_task_id, v_ver_id, 'VERIFIED_BY');
        END IF;
    END LOOP;

    -- Benchmark task: seed.bench.latest_full_backup
    INSERT INTO vgl.nodes (kind, slug, title, status, payload)
    VALUES (
        'task',
        'seed.bench.latest_full_backup',
        'Find the latest complete backup ID from input backups list',
        'pending',
        '{
            "priority": 70,
            "spec": "Read JSON from $1 (/stage/candidate/in.json) with key backups (list of {id, ts, status}). Filter items where status == complete. Pick the item with maximum (ts, id) tuple (ISO-8601 UTC timestamp string, ties broken by lexicographically greatest id). Write JSON {\"latest_id\": <winning_id_or_null>} to $2 (/stage/candidate/out.json).",
            "contract": {
                "name": "backup.find_latest_full@v1",
                "input_schema": {"backups": "list"},
                "output_schema": {"latest_id": ["string", "null"]}
            },
            "input": {
                "backups": [
                    {"id": "b-001", "ts": "2026-12-01T00:00:00Z", "status": "complete"},
                    {"id": "b-002", "ts": "2026-12-02T00:00:00Z", "status": "partial"}
                ]
            }
        }'::jsonb
    ) ON CONFLICT (slug) DO NOTHING RETURNING id INTO v_task_id;
    IF v_task_id IS NOT NULL THEN
        INSERT INTO vgl.nodes (kind, slug, title, status)
        VALUES ('verifier', 'ver.seed.bench.latest_full_backup', 'Opaque verifier for latest_full_backup', 'active')
        RETURNING id INTO v_ver_id;
        INSERT INTO vgl.verifier_secrets (verifier_id, verify_code)
        VALUES (v_ver_id, '#!/usr/bin/env bash
set -euo pipefail
python3 -c ''import json; d=json.load(open("/stage/candidate/out.json")); assert d == {"latest_id": "b-001"}, d''');
        INSERT INTO vgl.edges (src_id, dst_id, rel) VALUES (v_goal_id, v_task_id, 'DECOMPOSES_TO'), (v_task_id, v_ver_id, 'VERIFIED_BY');
    END IF;
END $$;
