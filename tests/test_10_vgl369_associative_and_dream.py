"""Test 10: 369d VGL embeddings, associative FastPath, paradigm tags, and mode='dream'."""

from __future__ import annotations

import json
import math
import os
import unittest

from amikernel.contracts import match_pinned_skill, schemas_compatible
from amikernel.embed import EMBED_DIM, deterministic_embed_369
from amikernel.providers import classify_paradigm
from amikernel.runner import run_tick
from tests.helpers import (
    cleanup_temp_state_dir,
    connect_test_db,
    get_test_dsn,
    make_temp_state_dir,
    reset_and_load_schema,
)


def _cosine(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b))


class TestVgl369AssociativeAndDream(unittest.TestCase):
    def test_deterministic_embed_369_and_schemas_compatible_and_paradigm(self) -> None:
        v1 = deterministic_embed_369("Aggregate valid telemetry samples into count, min_val, max_val, mean_val")
        v2 = deterministic_embed_369("Filter telemetry samples where ok is true and compute count, min_val, max_val, mean_val")
        v3 = deterministic_embed_369("Verify /proc/meminfo MemTotal and /gen/bin read-only status")
        self.assertEqual(len(v1), EMBED_DIM)
        self.assertAlmostEqual(math.sqrt(sum(x * x for x in v1)), 1.0, places=5)
        self.assertGreater(_cosine(v1, v2), _cosine(v1, v3))

        c_a = {"input_schema": {"samples": "list"}, "output_schema": {"count": "int", "mean_val": "float"}}
        c_b = {"name": "x@v1", "input_schema": {"samples": "array"}, "output_schema": {"count": "integer", "mean_val": "number"}}
        c_bad = {"input_schema": {"samples": "list"}, "output_schema": {"strictly_increasing": "bool"}}
        self.assertTrue(schemas_compatible(c_a, c_b))
        self.assertFalse(schemas_compatible(c_a, c_bad))

        self.assertEqual(classify_paradigm("openai/gpt-5.4-mini"), "transformer")
        self.assertEqual(classify_paradigm("inception/mercury-coder"), "dllm")
        self.assertEqual(classify_paradigm("liquid/lfm-2.5-1.2b"), "liquid")
        self.assertEqual(classify_paradigm("ibm/granite-4.0-h-micro-mamba"), "ssm_recurrent")

    def test_live_associative_fastpath_and_dream_consolidation(self) -> None:
        if os.name == "nt":
            self.skipTest("bwrap integration runs on Linux CI")
            return
        try:
            conn = connect_test_db()
        except Exception as exc:
            self.skipTest(f"PostgreSQL unavailable: {exc}")
            return

        tmp_dir = make_temp_state_dir()
        prev_embed_mode = os.environ.get("AMI_EMBED_MODE")
        os.environ["AMI_EMBED_MODE"] = "deterministic"
        try:
            reset_and_load_schema(conn)
            rollup_code = (
                "#!/usr/bin/env python3\n"
                "import json, sys\n"
                "d = json.load(open(sys.argv[1]))\n"
                "vals = [float(x['val']) for x in d['samples'] if x.get('ok') is True]\n"
                "out = {'count': len(vals), 'min_val': min(vals), 'max_val': max(vals), 'mean_val': round(sum(vals)/len(vals), 4)}\n"
                "json.dump(out, open(sys.argv[2], 'w'))\n"
            )
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO vgl.nodes (kind, slug, title, status, code, exec_lang, payload)
                    VALUES ('skill', 'skill.c4.rollup', 'Aggregate valid telemetry samples into count, min_val, max_val, mean_val',
                            'verified', %s, 'python3', %s::jsonb)
                    """,
                    (
                        rollup_code,
                        json.dumps({
                            "contract": {
                                "name": "telemetry.rollup_window@v1",
                                "input_schema": {"samples": "list"},
                                "output_schema": {"count": "int", "min_val": "float", "max_val": "float", "mean_val": "float"},
                            },
                            "reuse_count": 0,
                        }),
                    ),
                )
                cur.execute(
                    """
                    INSERT INTO vgl.nodes (kind, slug, title, status, exec_lang, payload)
                    VALUES ('task', 'task.c4.unkeyed', 'Aggregate valid telemetry samples into count, min_val, max_val, mean_val',
                            'pending', 'python3', %s::jsonb)
                    RETURNING id
                    """,
                    (
                        json.dumps({
                            "priority": 90,
                            "spec": "Filter telemetry samples where ok is true and aggregate val.",
                            "contract": {
                                "input_schema": {"samples": "list"},
                                "output_schema": {"count": "int", "min_val": "float", "max_val": "float", "mean_val": "float"},
                            },
                            "input": {"samples": [{"val": 2.0, "ok": True}, {"val": 99.0, "ok": False}, {"val": 6.0, "ok": True}]},
                        }),
                    ),
                )
                tid = cur.fetchone()[0]
                cur.execute("INSERT INTO vgl.nodes (kind, slug, title, status) VALUES ('verifier', 'ver.c4.unkeyed', 'V', 'active') RETURNING id")
                vid = cur.fetchone()[0]
                cur.execute(
                    "INSERT INTO vgl.verifier_secrets (verifier_id, verify_code) VALUES (%s, %s)",
                    (vid, "#!/usr/bin/env bash\npython3 -c 'import json; d=json.load(open(\"/stage/candidate/out.json\")); assert d=={\"count\":2,\"min_val\":2.0,\"max_val\":6.0,\"mean_val\":4.0}'\n"),
                )
                cur.execute("INSERT INTO vgl.edges (src_id, dst_id, rel) VALUES (%s, %s, 'VERIFIED_BY')", (tid, vid))
            conn.commit()

            from amikernel.embed import backfill_missing_embeddings
            backfill_missing_embeddings(conn, mode="deterministic")
            conn.commit()

            # 1. Unkeyed associative recall in strict offline mode (0 LLM tokens)
            r_assoc = run_tick(dsn=get_test_dsn(), state_dir=tmp_dir, provider_mode="offline")
            self.assertEqual(r_assoc["outcome"], "VERIFIED")
            self.assertTrue(r_assoc["fastpath"])

            # 2. Seed two competing skills for ops.anomaly_zscore@v1 -> AMBIGUOUS -> dream resolves
            slow_code = (
                "#!/usr/bin/env python3\n"
                "import json, sys, time\n"
                "time.sleep(0.15)\n"
                "d = json.load(open(sys.argv[1]))\n"
                "s = d['series']; m = sum(s)/len(s); sd = (sum((x-m)**2 for x in s)/len(s))**0.5\n"
                "a = [x for x in s if sd > 0 and abs(x-m)/sd > d['z_limit']]\n"
                "json.dump({'anomalies': a, 'flagged': len(a)}, open(sys.argv[2], 'w'))\n"
            )
            fast_code = slow_code.replace("time.sleep(0.15)\n", "")
            contract_z = {
                "name": "ops.anomaly_zscore@v1",
                "input_schema": {"series": "list", "z_limit": "float"},
                "output_schema": {"anomalies": "list", "flagged": "int"},
            }
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO vgl.nodes (kind, slug, title, status, code, exec_lang, payload) VALUES ('skill', 'skill.z.slow', 'Slow Z', 'verified', %s, 'python3', %s::jsonb)",
                    (slow_code, json.dumps({"contract": contract_z, "reuse_count": 0})),
                )
                cur.execute(
                    "INSERT INTO vgl.nodes (kind, slug, title, status, code, exec_lang, payload) VALUES ('skill', 'skill.z.fast', 'Fast Z', 'verified', %s, 'python3', %s::jsonb)",
                    (fast_code, json.dumps({"contract": contract_z, "reuse_count": 0})),
                )
                cur.execute(
                    "INSERT INTO vgl.nodes (kind, slug, title, status, exec_lang, payload) VALUES ('task', 'task.z.exam', 'Exam Z', 'verified', 'python3', %s::jsonb) RETURNING id",
                    (json.dumps({"contract": contract_z, "input": {"series": [1, 1, 1, 1, 1, 10], "z_limit": 2.0}}),),
                )
                ztid = cur.fetchone()[0]
                cur.execute("INSERT INTO vgl.nodes (kind, slug, title, status) VALUES ('verifier', 'ver.z.exam', 'VZ', 'active') RETURNING id")
                zvid = cur.fetchone()[0]
                cur.execute(
                    "INSERT INTO vgl.verifier_secrets (verifier_id, verify_code) VALUES (%s, %s)",
                    (zvid, "#!/usr/bin/env bash\npython3 -c 'import json; d=json.load(open(\"/stage/candidate/out.json\")); assert d=={\"anomalies\":[10],\"flagged\":1}'\n"),
                )
                cur.execute("INSERT INTO vgl.edges (src_id, dst_id, rel) VALUES (%s, %s, 'VERIFIED_BY')", (ztid, zvid))
            conn.commit()

            _, status_before = match_pinned_skill({"contract": {"name": "ops.anomaly_zscore@v1"}}, [
                {"slug": "skill.z.slow", "payload": {"contract": contract_z}},
                {"slug": "skill.z.fast", "payload": {"contract": contract_z}},
            ])
            self.assertEqual(status_before, "AMBIGUOUS")

            # Empty task queue -> enters mode='dream'
            r_dream = run_tick(dsn=get_test_dsn(), state_dir=tmp_dir, provider_mode="offline")
            self.assertEqual(r_dream["mode"], "dream")
            self.assertEqual(r_dream["outcome"], "VERIFIED")
            self.assertEqual(r_dream["archived"], 1)

            with conn.cursor() as cur:
                cur.execute("SELECT status FROM vgl.nodes WHERE slug = 'skill.z.slow'")
                self.assertEqual(cur.fetchone()[0], "archived")
                cur.execute("SELECT status FROM vgl.nodes WHERE slug = 'skill.z.fast'")
                self.assertEqual(cur.fetchone()[0], "verified")

            # Second immediate idle tick must NOT re-trigger dream (max 1x/24h)
            r_idle = run_tick(dsn=get_test_dsn(), state_dir=tmp_dir, provider_mode="offline")
            self.assertNotEqual(r_idle.get("mode"), "dream")
        finally:
            if prev_embed_mode is None:
                os.environ.pop("AMI_EMBED_MODE", None)
            else:
                os.environ["AMI_EMBED_MODE"] = prev_embed_mode
            conn.close()
            cleanup_temp_state_dir(tmp_dir)


if __name__ == "__main__":
    unittest.main()
