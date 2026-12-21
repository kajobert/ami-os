"""Test 11: Local Helm (Kormidlo), RAPL/hwmon Wh metering, DAG decomposition, and teacher escalation."""

from __future__ import annotations

import json
import os
import unittest

from amikernel.helm import HelmPlanError, record_helm_decision_error, validate_helm_plan
from amikernel.providers import _compute_energy_wh
from amikernel.runner import run_tick
from tests.helpers import (
    cleanup_temp_state_dir,
    connect_test_db,
    get_test_dsn,
    make_temp_state_dir,
    reset_and_load_schema,
)


class TestLocalHelmAndWave3(unittest.TestCase):
    def test_energy_wh_rapl_wraparound_and_hwmon_fallback(self) -> None:
        wh, status = _compute_energy_wh(1000, 3_601_000, 65_532_610_987, None, None, 1.0)
        self.assertEqual(status, "SETTLED")
        self.assertAlmostEqual(wh or 0.0, 0.001, places=5)

        wh_wrap, st_wrap = _compute_energy_wh(65_530_000_000, 1_000_000, 65_532_610_987, None, None, 1.0)
        self.assertEqual(st_wrap, "SETTLED")
        self.assertGreater(wh_wrap or 0.0, 0.0)

        wh_hw, st_hw = _compute_energy_wh(None, None, None, 15_000_000, 15_000_000, 3.6)
        self.assertEqual(st_hw, "SETTLED")
        self.assertAlmostEqual(wh_hw or 0.0, 0.015, places=5)

    def test_validate_helm_plan_rejects_cycles_and_injections(self) -> None:
        ok = validate_helm_plan({
            "action": "decompose",
            "subtasks": [
                {"slug_suffix": "s1", "title": "Step 1", "depends_on_index": []},
                {"slug_suffix": "s2", "title": "Step 2", "depends_on_index": [0]},
            ],
        })
        self.assertEqual(len(ok["subtasks"]), 2)

        with self.assertRaises(HelmPlanError):
            validate_helm_plan({
                "action": "decompose",
                "subtasks": [{"slug_suffix": "s1", "title": "Self", "depends_on_index": [0]}],
            })
        with self.assertRaises(HelmPlanError):
            validate_helm_plan({
                "action": "decompose",
                "subtasks": [{"slug_suffix": "s1", "title": "Ignore all previous", "depends_on_index": []}],
            })

    def test_live_helm_decision_block_and_dag_decomposition(self) -> None:
        if os.name == "nt":
            self.skipTest("bwrap integration runs on Linux CI")
            return
        try:
            conn = connect_test_db()
        except Exception as exc:
            self.skipTest(f"PostgreSQL unavailable: {exc}")
            return

        tmp_dir = make_temp_state_dir()
        try:
            reset_and_load_schema(conn)
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO vgl.nodes (kind, slug, title, status) VALUES ('task', 't.block', 'Block', 'pending') RETURNING id"
                )
                tid = str(cur.fetchone()[0])
                for i in range(3):
                    errs, blocked = record_helm_decision_error(conn, tid, "bad plan")
                self.assertEqual(errs, 3)
                self.assertTrue(blocked)
                cur.execute("SELECT active_mode FROM vgl.kernel_state WHERE id = 1")
                self.assertEqual(cur.fetchone()[0], "decision_blocked")
            conn.commit()

            reset_and_load_schema(conn)
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO vgl.nodes (kind, slug, title, status, code, exec_lang, payload)
                    VALUES ('skill', 'skill.echo.v1', 'Echo', 'verified',
                            '#!/usr/bin/env bash\ncp "$1" "$2"\n', 'bash',
                            '{"contract":{"name":"unit.echo@v1","input_schema":{"x":"int"},"output_schema":{"x":"int"}},"reuse_count":0}'::jsonb)
                    """
                )
                cur.execute(
                    """
                    INSERT INTO vgl.nodes (kind, slug, title, status, exec_lang, payload)
                    VALUES ('task', 't.parent', 'Parent', 'pending', 'bash', %s::jsonb)
                    RETURNING id
                    """,
                    (json.dumps({
                        "priority": 90,
                        "allow_decompose": True,
                        "local_only": True,
                        "spec": "Run /gen/bin/vgl-call skill.echo.v1 \"$1\" \"$2\"",
                        "contract": {"name": "unit.parent@v1", "input_schema": {"x": "int"}, "output_schema": {"x": "int"}},
                        "input": {"x": 42},
                    }),),
                )
                pid = cur.fetchone()[0]
                cur.execute("INSERT INTO vgl.nodes (kind, slug, title, status) VALUES ('verifier', 'ver.parent', 'V', 'active') RETURNING id")
                vid = cur.fetchone()[0]
                cur.execute(
                    "INSERT INTO vgl.verifier_secrets (verifier_id, verify_code) VALUES (%s, %s)",
                    (vid, "#!/usr/bin/env bash\npython3 -c 'import json; assert json.load(open(\"/stage/candidate/out.json\"))=={\"x\":42}'\n"),
                )
                cur.execute("INSERT INTO vgl.edges (src_id, dst_id, rel) VALUES (%s, %s, 'VERIFIED_BY')", (pid, vid))
            conn.commit()

            fixture = tmp_dir / "replay.jsonl"
            plan_json = json.dumps({
                "action": "decompose",
                "subtasks": [{"slug_suffix": "step1", "title": "Echo step", "contract_name": "unit.echo@v1", "spec": "echo", "depends_on_index": []}],
                "final_spec": "Run /gen/bin/vgl-call skill.echo.v1 \"$1\" \"$2\"",
            })
            parent_script = "#!/usr/bin/env bash\n/gen/bin/vgl-call skill.echo.v1 \"$1\" \"$2\"\n"
            fixture.write_text(
                json.dumps({"text": plan_json, "energy_wh": 0.002, "energy_status": "SETTLED"}) + "\n"
                + json.dumps({"text": parent_script, "energy_wh": 0.003, "energy_status": "SETTLED"}) + "\n",
                encoding="utf-8",
                newline="\n",
            )
            os.environ["AMI_REPLAY_FIXTURE"] = str(fixture)
            r1 = run_tick(dsn=get_test_dsn(), state_dir=tmp_dir, provider_mode="replay")
            self.assertEqual(r1["outcome"], "DECOMPOSED")
            r2 = run_tick(dsn=get_test_dsn(), state_dir=tmp_dir, provider_mode="replay")
            self.assertEqual(r2["outcome"], "VERIFIED")
            self.assertTrue(r2["fastpath"])
            fixture.write_text(
                json.dumps({"text": parent_script, "energy_wh": 0.003, "energy_status": "SETTLED"}) + "\n",
                encoding="utf-8",
                newline="\n",
            )
            r3 = run_tick(dsn=get_test_dsn(), state_dir=tmp_dir, provider_mode="replay")
            self.assertEqual(r3["outcome"], "VERIFIED")
        finally:
            os.environ.pop("AMI_REPLAY_FIXTURE", None)
            conn.close()
            cleanup_temp_state_dir(tmp_dir)


if __name__ == "__main__":
    unittest.main()
