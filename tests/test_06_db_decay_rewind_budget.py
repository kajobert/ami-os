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


if __name__ == "__main__":
    unittest.main()
