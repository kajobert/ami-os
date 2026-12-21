"""Test 06: DB decay, verifier edge protection, append-only rewind, budget ledger."""

from __future__ import annotations

import json
import unittest

from amikernel.gates import BudgetExceededError, reserve_budget, settle_budget
from tests.helpers import connect_test_db, reset_and_load_schema


class TestDbDecayRewindBudget(unittest.TestCase):
    def setUp(self) -> None:
        try:
            self.conn = connect_test_db()
        except Exception as exc:
            self.skipTest(f"PostgreSQL unavailable: {exc}")
            return
        reset_and_load_schema(self.conn)

    def tearDown(self) -> None:
        if hasattr(self, "conn") and self.conn:
            self.conn.close()

    def test_apply_selection_pressure_and_active_dependency_protection(self) -> None:
        with self.conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO vgl.nodes (kind, slug, title, status, weight)
                VALUES ('skill', 'protected-skill', 'Protected', 'verified', 0.01)
                RETURNING id
                """
            )
            skill_id = cur.fetchone()[0]
            cur.execute(
                """
                INSERT INTO vgl.nodes (kind, slug, title, status, weight)
                VALUES ('task', 'active-task', 'Active Task', 'pending', 1.0)
                RETURNING id
                """
            )
            task_id = cur.fetchone()[0]
            cur.execute(
                "INSERT INTO vgl.edges (src_id, dst_id, rel) VALUES (%s, %s, 'SOLVED_BY')",
                (task_id, skill_id),
            )
            cur.execute("SELECT vgl.apply_selection_pressure(72.0, 0.05)")
            cur.execute("SELECT status FROM vgl.nodes WHERE id = %s", (skill_id,))
            status = cur.fetchone()[0]
        self.conn.commit()
        self.assertEqual(status, "verified")

    def test_protect_last_verifier_edge(self) -> None:
        with self.conn.cursor() as cur:
            cur.execute(
                "INSERT INTO vgl.nodes (kind, slug, title, status) VALUES ('task', 't1', 'T1', 'pending') RETURNING id"
            )
            t_id = cur.fetchone()[0]
            cur.execute(
                "INSERT INTO vgl.nodes (kind, slug, title, status) VALUES ('verifier', 'v1', 'V1', 'verified') RETURNING id"
            )
            v_id = cur.fetchone()[0]
            cur.execute(
                "INSERT INTO vgl.edges (src_id, dst_id, rel) VALUES (%s, %s, 'VERIFIED_BY') RETURNING id",
                (t_id, v_id),
            )
            edge_id = cur.fetchone()[0]
        self.conn.commit()

        with self.assertRaises(Exception):
            with self.conn.cursor() as cur:
                cur.execute("DELETE FROM vgl.edges WHERE id = %s", (edge_id,))
            self.conn.commit()
        self.conn.rollback()

    def test_rewind_to_tick_is_append_only(self) -> None:
        with self.conn.cursor() as cur:
            cur.execute(
                "INSERT INTO vgl.tick_journal (mode, outcome, summary) VALUES ('task', 'VERIFIED', 't1') RETURNING tick_seq"
            )
            t1 = cur.fetchone()[0]
            cur.execute("SELECT set_config('vgl.current_tick_seq', %s, true)", (str(t1 + 1),))
            cur.execute(
                "INSERT INTO vgl.tick_journal (mode, outcome, summary) VALUES ('task', 'VERIFIED', 't2') RETURNING tick_seq"
            )
            cur.execute("SELECT vgl.rewind_to_tick(%s)", (t1,))
            res = cur.fetchone()[0]
            if isinstance(res, str):
                res = json.loads(res)
            cur.execute("SELECT outcome FROM vgl.tick_journal WHERE tick_seq = %s", (res["rewind_tick_seq"],))
            outcome = cur.fetchone()[0]
        self.conn.commit()
        self.assertEqual(outcome, "REWIND")

    def test_budget_ledger_usd_and_wh_and_unknown(self) -> None:
        reserve_budget(self.conn, "req-usd-1", "usd", 0.05)
        settle_budget(self.conn, "req-usd-1", 0.02, 100, 50, "SETTLED")
        reserve_budget(self.conn, "req-wh-1", "wh", 1.0)
        settle_budget(self.conn, "req-wh-1", None, 10, 5, "UNKNOWN")
        self.conn.commit()

        with self.conn.cursor() as cur:
            cur.execute("UPDATE vgl.budget_limits SET daily_limit = 0.02 WHERE resource = 'usd'")
        self.conn.commit()

        with self.assertRaises(BudgetExceededError):
            reserve_budget(self.conn, "req-usd-2", "usd", 0.01)
        self.conn.rollback()

    def test_homeostasis_shadow_satya_zero_without_proof(self) -> None:
        import json
        with self.conn.cursor() as cur:
            cur.execute("SELECT vgl.compute_homeostasis_shadow(NULL, 0.0)")
            r0 = cur.fetchone()[0]
            if isinstance(r0, str):
                r0 = json.loads(r0)
            self.assertEqual(r0["satya_trust"], 0.0)

            cur.execute("INSERT INTO vgl.nodes (kind, slug, title, status) VALUES ('verifier', 'ver.ask', 'V', 'active') RETURNING id")
            vid = cur.fetchone()[0]
            cur.execute("INSERT INTO vgl.verifier_secrets (verifier_id, verify_code) VALUES (%s, 'true')", (vid,))
            cur.execute("INSERT INTO vgl.nodes (kind, slug, title, status, code, exec_lang) VALUES ('skill', 'sk.ask', 'S', 'verified', '#!/bin/bash\ntrue', 'bash') RETURNING id")
            sid = cur.fetchone()[0]
            cur.execute("INSERT INTO vgl.edges (src_id, dst_id, rel) VALUES (%s, %s, 'VERIFIED_BY')", (sid, vid))
            cur.execute("INSERT INTO vgl.tick_journal (mode, outcome, summary) VALUES ('task', 'VERIFIED', 'OK') RETURNING tick_seq")
            tseq = cur.fetchone()[0]
            cur.execute("SELECT vgl.compute_homeostasis_shadow(%s, 0.0)", (tseq,))
            r1 = cur.fetchone()[0]
            if isinstance(r1, str):
                r1 = json.loads(r1)
            self.assertGreater(r1["satya_trust"], 0.5)
        self.conn.commit()

    def test_homeostasis_shadow_subnormal_and_long_sleep_no_underflow(self) -> None:
        with self.conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO vgl.homeostasis_log (
                    tick_seq, a_stress, satya_trust, fatigue, kaizen_drive,
                    growth_credit, host_pressure, shadow_only, created_at
                ) VALUES (107, 3e-45, 3e-45, 3e-45, 3e-45, 0.0, 0.0, TRUE, now() - interval '1 hour')
                """
            )
            cur.execute("SELECT vgl.compute_homeostasis_shadow(108, 0.0)")
            r0 = cur.fetchone()[0]
            if isinstance(r0, str):
                r0 = json.loads(r0)
            self.assertEqual(r0["a_stress"], 0.0)

            cur.execute("UPDATE vgl.homeostasis_log SET created_at = now() - interval '600 hours'")
            cur.execute(
                "INSERT INTO vgl.tick_journal (mode, outcome, summary, created_at) VALUES ('task', 'VERIFIED', 'old', now() - interval '20000 hours')"
            )
            cur.execute(
                "INSERT INTO vgl.nodes (kind, slug, title, status) VALUES ('skill', 'sk.old', 'Old', 'verified') RETURNING id"
            )
            s1 = cur.fetchone()[0]
            cur.execute(
                "INSERT INTO vgl.nodes (kind, slug, title, status) VALUES ('skill', 'sk.old2', 'Old2', 'verified') RETURNING id"
            )
            s2 = cur.fetchone()[0]
            cur.execute(
                "INSERT INTO vgl.edges (src_id, dst_id, rel, last_used_at) VALUES (%s, %s, 'CALLS_SKILL', now() - interval '20000 hours')",
                (s1, s2),
            )
            cur.execute("UPDATE vgl.kernel_state SET last_gc_at = now() - interval '20000 hours' WHERE id = 1")

            cur.execute("SELECT vgl.compute_homeostasis_shadow(109, 0.15)")
            r1 = cur.fetchone()[0]
            if isinstance(r1, str):
                r1 = json.loads(r1)
            self.assertGreaterEqual(r1["a_stress"], 0.0)
            self.assertLessEqual(r1["a_stress"], 1.0)

            cur.execute("SELECT vgl.apply_selection_pressure(1.0, 0.05)")
            gc_res = cur.fetchone()[0]
            if isinstance(gc_res, str):
                gc_res = json.loads(gc_res)
            self.assertGreaterEqual(gc_res["decayed_edges"], 1)
        self.conn.commit()

    def test_stage_cleanup_on_error_and_task_schedule_dag(self) -> None:
        from amikernel.runner import _fetch_next_task, run_tick
        from tests.helpers import cleanup_temp_state_dir, make_temp_state_dir

        tmp_dir = make_temp_state_dir()
        try:
            with self.assertRaises(Exception):
                run_tick(dsn="postgresql://invalid", state_dir=tmp_dir)
            leaked = list((tmp_dir / "stage").glob("tick-*"))
            self.assertEqual(leaked, [])
        finally:
            cleanup_temp_state_dir(tmp_dir)

        with self.conn.cursor() as cur:
            cur.execute(
                "INSERT INTO vgl.nodes (kind, slug, title, status) VALUES ('task', 'dep.task', 'Dep', 'pending') RETURNING id"
            )
            dep_id = cur.fetchone()[0]
            cur.execute(
                """
                INSERT INTO vgl.nodes (kind, slug, title, status, payload)
                VALUES ('task', 'main.task', 'Main', 'pending', jsonb_build_object('priority', 99, 'eligible_after', (now() + interval '1 hour')::text))
                RETURNING id
                """
            )
            main_id = cur.fetchone()[0]
            cur.execute(
                "INSERT INTO vgl.edges (src_id, dst_id, rel) VALUES (%s, %s, 'DEPENDS_ON')",
                (main_id, dep_id),
            )
            picked = _fetch_next_task(self.conn)
            self.assertIsNotNone(picked)
            self.assertEqual(picked["slug"], "dep.task")

            cur.execute("UPDATE vgl.nodes SET status = 'verified' WHERE id = %s", (dep_id,))
            cur.execute(
                "UPDATE vgl.nodes SET payload = jsonb_set(payload, '{eligible_after}', to_jsonb((now() - interval '1 minute')::text)) WHERE id = %s",
                (main_id,),
            )
            picked2 = _fetch_next_task(self.conn)
            self.assertIsNotNone(picked2)
            self.assertEqual(picked2["slug"], "main.task")
        self.conn.commit()

    def test_periodic_drive_reverification_and_calls_skill_reuse(self) -> None:
        from pathlib import Path
        from amikernel.runner import _fetch_next_task, _record_calls_skill_dag
        from tests.helpers import ROOT, cleanup_temp_state_dir, make_temp_state_dir

        tmp_dir = make_temp_state_dir()
        try:
            trace = tmp_dir / "stage" / "candidate" / "call_trace.jsonl"
            trace.write_text('{"skill":"sk.caller","depth":1}\n{"skill":"sk.helper","depth":2}\n', encoding="utf-8")
            with self.conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO vgl.nodes (kind, slug, title, status, payload) VALUES ('skill', 'sk.caller', 'Caller', 'verified', '{\"reuse_count\":0}'::jsonb) RETURNING id"
                )
                caller_id = str(cur.fetchone()[0])
                cur.execute(
                    "INSERT INTO vgl.nodes (kind, slug, title, status, payload) VALUES ('skill', 'sk.helper', 'Helper', 'verified', '{\"reuse_count\":0}'::jsonb) RETURNING id"
                )
                helper_id = str(cur.fetchone()[0])
            _record_calls_skill_dag(self.conn, caller_id, trace)
            with self.conn.cursor() as cur:
                cur.execute("SELECT (payload->>'reuse_count')::int FROM vgl.nodes WHERE id = %s::uuid", (caller_id,))
                self.assertEqual(cur.fetchone()[0], 0)
                cur.execute("SELECT (payload->>'reuse_count')::int FROM vgl.nodes WHERE id = %s::uuid", (helper_id,))
                self.assertEqual(cur.fetchone()[0], 1)
                cur.execute("SELECT count(*) FROM vgl.edges WHERE src_id = %s::uuid AND dst_id = %s::uuid AND rel = 'CALLS_SKILL'", (caller_id, caller_id))
                self.assertEqual(cur.fetchone()[0], 0)

                cur.execute((ROOT / "sql" / "seeds" / "genesis_seed.sql").read_text(encoding="utf-8"))
                cur.execute((ROOT / "sql" / "seeds" / "school_wave1.sql").read_text(encoding="utf-8"))
                cur.execute("UPDATE vgl.nodes SET status = 'verified' WHERE slug LIKE 'boot.%' OR slug = 'seed.bench.latest_full_backup'")
                picked = _fetch_next_task(self.conn)
                self.assertIsNotNone(picked)
                self.assertEqual(picked["slug"], "school.c1.host_health_snapshot")
            self.conn.commit()

            with self.conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO vgl.nodes (kind, slug, title, status, code, exec_lang, payload)
                    VALUES ('skill', 'sk.unit.echo', 'Echo', 'verified', '#!/usr/bin/env bash
cp "$1" "$2"
', 'bash', '{"contract":{"name":"unit.echo@v1"},"reuse_count":0}'::jsonb)
                    """
                )
                cur.execute(
                    """
                    INSERT INTO vgl.nodes (kind, slug, title, status, payload)
                    VALUES ('task', 'task.unit.echo', 'Echo Task', 'pending', '{"priority":999,"contract":{"name":"unit.echo@v1"},"input":{"ok":true}}'::jsonb)
                    """
                )
            self.conn.commit()
            from amikernel.runner import run_tick
            from tests.helpers import get_test_dsn
            res = run_tick(dsn=get_test_dsn(), state_dir=tmp_dir, provider_mode="offline")
            self.assertEqual(res["outcome"], "VERIFIED")
            self.assertTrue(res["fastpath"])
        finally:
            cleanup_temp_state_dir(tmp_dir)


if __name__ == "__main__":
    unittest.main()
