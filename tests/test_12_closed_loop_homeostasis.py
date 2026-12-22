"""Test 12: Closed-loop homeostasis physiology, node GC, credit spend, and kaizen mode."""

from __future__ import annotations

import os
import unittest

import psycopg

from tests.helpers import connect_test_db, reset_and_load_schema


class TestClosedLoopHomeostasis(unittest.TestCase):
    def setUp(self) -> None:
        self.conn = connect_test_db()
        reset_and_load_schema(self.conn)
        self.conn.autocommit = True

    def tearDown(self) -> None:
        self.conn.close()

    def test_kaizen_mode_allowed_and_credit_consumed(self) -> None:
        with self.conn.cursor() as cur:
            cur.execute("DELETE FROM vgl.homeostasis_log")
            cur.execute("DELETE FROM vgl.tick_journal")
            cur.execute(
                "INSERT INTO vgl.tick_journal (mode, outcome, usd_spent, wh_spent, created_at) "
                "VALUES ('kaizen', 'VERIFIED', 0, 0.05, now() - interval '10 minutes')"
            )
            cur.execute("SELECT vgl.compute_homeostasis_shadow(1::bigint, 0.0::real, 0.0::double precision)")
            res = cur.fetchone()[0]
            self.assertFalse(res["shadow_only"])

            cur.execute(
                "UPDATE vgl.homeostasis_log SET growth_credit = 0.90, created_at = now() - interval '1 minute'"
            )
            cur.execute("SELECT vgl.compute_homeostasis_shadow(2::bigint, 0.0::real, -0.50::double precision)")
            res2 = cur.fetchone()[0]
            self.assertAlmostEqual(float(res2["growth_credit"]), 0.40, places=2)

            cur.execute("SELECT details FROM vgl.homeostasis_log ORDER BY id DESC LIMIT 1")
            det = cur.fetchone()[0]
            self.assertGreater(float(det["g"]), 0.0, "wh_spent should count toward metabolic activity g")
            self.assertLess(float(det["idle_h"]), 1.0, "wh_spent should reset idle_h")
            self.assertEqual(float(det["credit_delta"]), -0.5)

    def test_satya_trust_forgets_old_failures(self) -> None:
        with self.conn.cursor() as cur:
            cur.execute("DELETE FROM vgl.homeostasis_log")
            cur.execute("DELETE FROM vgl.tick_journal")
            cur.execute("SELECT vgl.apply_selection_pressure(72.0, 0.05)")
            # 10 ancient failures (10 days ago) vs 2 recent verified ticks
            for _ in range(10):
                cur.execute(
                    "INSERT INTO vgl.tick_journal (mode, outcome, created_at) "
                    "VALUES ('task', 'FAILED', now() - interval '240 hours')"
                )
            for _ in range(2):
                cur.execute(
                    "INSERT INTO vgl.tick_journal (mode, outcome, created_at) "
                    "VALUES ('drive', 'VERIFIED', now() - interval '10 minutes')"
                )
            cur.execute("SELECT vgl.compute_homeostasis_shadow(1::bigint, 0.0::real)")
            cur.execute("SELECT details FROM vgl.homeostasis_log ORDER BY id DESC LIMIT 1")
            det = cur.fetchone()[0]
            self.assertGreater(float(det["ok_w"]), float(det["bad_w"]))

    def test_selection_pressure_decays_and_archives_unused_skills(self) -> None:
        with self.conn.cursor() as cur:
            cur.execute(
                "INSERT INTO vgl.nodes (kind, slug, title, status, code, exec_lang, payload, weight, last_used_at) "
                "VALUES ('task', 't.gc.old_verified', 'Done task', 'verified', NULL, NULL, '{}'::jsonb, 1.0, now() - interval '20 days') "
                "ON CONFLICT (slug) DO UPDATE SET status = 'verified' RETURNING id"
            )
            t_id = cur.fetchone()[0]
            cur.execute(
                "INSERT INTO vgl.nodes (kind, slug, title, status, code, exec_lang, payload, weight, last_used_at) "
                "VALUES ('skill', 's.gc.unused_old', 'Unused skill', 'verified', '#!/usr/bin/env bash\necho ok', 'bash', "
                "'{\"reuse_count\":0}'::jsonb, 0.04, now() - interval '20 days') "
                "ON CONFLICT (slug) DO UPDATE SET status = 'verified', weight = 0.04, last_used_at = now() - interval '20 days' RETURNING id"
            )
            s_id = cur.fetchone()[0]
            cur.execute(
                "INSERT INTO vgl.edges (src_id, dst_id, rel) VALUES (%s, %s, 'SOLVED_BY') ON CONFLICT DO NOTHING",
                (t_id, s_id),
            )
            cur.execute("UPDATE vgl.kernel_state SET last_gc_at = now() - interval '10 days' WHERE id = 1")
            cur.execute("SELECT vgl.apply_selection_pressure(72.0, 0.05)")
            gc_res = cur.fetchone()[0]
            self.assertGreaterEqual(int(gc_res["decayed_nodes"]), 1)
            self.assertGreaterEqual(int(gc_res["archived_nodes"]), 1)
            cur.execute("SELECT status FROM vgl.nodes WHERE id = %s", (s_id,))
            self.assertEqual(cur.fetchone()[0], "archived")


if __name__ == "__main__":
    unittest.main()
