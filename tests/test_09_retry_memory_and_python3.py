"""Test 09: Candidate retry error memory (opaque-safe) and native python3 support."""

from __future__ import annotations

import json
import os
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

from amikernel.gates import PreflightError, preflight_candidate_code
from amikernel.providers import InferenceResult
from amikernel.runner import run_tick
from tests.helpers import (
    cleanup_temp_state_dir,
    connect_test_db,
    get_test_dsn,
    make_temp_state_dir,
    reset_and_load_schema,
)


class _FakeCursor:
    def __init__(self, state: dict) -> None:
        self.state = state
        self._last_rows: list[tuple] = []

    def __enter__(self) -> _FakeCursor:
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def execute(self, sql: str, params: tuple = ()) -> None:
        s = " ".join(sql.split())
        if "FROM vgl.kernel_state" in s and "thermal_throttled" in s:
            self._last_rows = [(False,)]
        elif "FROM vgl.nodes" in s and "kind = 'skill'" in s:
            self._last_rows = [(
                "44444444-4444-4444-4444-444444444444",
                "skill.helper",
                "Helper",
                "#!/bin/bash\ntrue",
                "bash",
                {"contract": {"name": "helper.c@v1", "output_schema": {"gen_readonly": "bool"}}},
            )]
        elif "FROM vgl.nodes n" in s and "n.kind = 'task'" in s:
            t = self.state["task"]
            self._last_rows = [(t["id"], t["slug"], t["title"], t["exec_lang"], t["payload"])]
        elif "FROM vgl.edges e" in s and "vgl.verifier_secrets" in s:
            self._last_rows = [("22222222-2222-2222-2222-222222222222", "#!/usr/bin/env bash\ntrue\n")]
        elif "nextval('vgl.tick_journal_tick_seq_seq')" in s:
            self.state["tick_seq"] += 1
            self._last_rows = [(self.state["tick_seq"],)]
        elif "INSERT INTO vgl.nodes" in s and "'skill'" in s:
            self.state["inserted_skill_exec_lang"] = params[3]
            self._last_rows = [("33333333-3333-3333-3333-333333333333",)]
        elif "UPDATE vgl.nodes SET status = %s" in s and "last_candidate_error" in s:
            self.state["task"]["status"] = params[0]
            self.state["task"]["payload"]["fail_count"] = params[1]
            self.state["task"]["payload"]["last_candidate_error"] = params[2]
            self._last_rows = []
        elif "UPDATE vgl.nodes SET status = 'verified'" in s:
            self.state["task"]["status"] = "verified"
            self.state["task"]["payload"].pop("last_candidate_error", None)
            self._last_rows = []
        elif "SELECT 1 FROM vgl.nodes WHERE slug = %s" in s:
            self._last_rows = []
        else:
            self._last_rows = []

    def fetchone(self) -> tuple | None:
        return self._last_rows[0] if self._last_rows else None

    def fetchall(self) -> list[tuple]:
        return list(self._last_rows)


class _FakeConn:
    def __init__(self, state: dict) -> None:
        self.state = state
        self.autocommit = False

    def __enter__(self) -> _FakeConn:
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def cursor(self) -> _FakeCursor:
        return _FakeCursor(self.state)

    def commit(self) -> None:
        return None


class TestRetryMemoryAndPython3(unittest.TestCase):
    def test_preflight_python3_and_shebang_detection(self) -> None:
        py_ok = "#!/usr/bin/env python3\nimport sys\nprint('ok')\n"
        self.assertEqual(preflight_candidate_code(py_ok, "python3"), "python3")
        self.assertEqual(preflight_candidate_code(py_ok, "bash"), "python3")

        with self.assertRaises(PreflightError):
            preflight_candidate_code("#!/usr/bin/env python3\ndef broken(:\n", "python3")

        with self.assertRaises(PreflightError):
            preflight_candidate_code("#!/usr/bin/env bash\necho ok\n", "python3")

    def test_retry_prompt_includes_candidate_error_and_never_verifier_stderr(self) -> None:
        tmp_dir = make_temp_state_dir()
        try:
            state = {
                "tick_seq": 0,
                "inserted_skill_exec_lang": None,
                "task": {
                    "id": "11111111-1111-1111-1111-111111111111",
                    "slug": "unit.py.task",
                    "title": "Python3 task",
                    "exec_lang": "python3",
                    "status": "pending",
                    "payload": {
                        "priority": 90,
                        "spec": "Write {\"ok\": true} to out.json",
                        "contract": {"name": "unit.py@v1", "output_schema": {"ok": "bool"}},
                        "input": {},
                    },
                },
            }
            prompts: list[str] = []

            class _FakeProvider:
                def complete(self, prompt: str, system: str = "", json_mode: bool = False, max_tokens: int = 1024) -> InferenceResult:
                    prompts.append(prompt)
                    return InferenceResult(
                        text="#!/usr/bin/env python3\nimport json, sys\nopen(sys.argv[2], 'w').write('{\"ok\": true}')\n",
                        tokens_in=10,
                        tokens_out=10,
                        cost_usd=0.0001,
                    )

            call_idx = {"n": 0}

            def _fake_bwrap(gen_dir, stage_root, data_dir, cmd, zone="candidate", env_extra=None, timeout_s=30):
                if zone == "candidate":
                    call_idx["n"] += 1
                    if call_idx["n"] == 1:
                        return subprocess.CompletedProcess(cmd, 1, "", "IndexError: list index out of range")
                    (stage_root / "candidate" / "out.json").write_text('{"ok": true}', encoding="utf-8")
                    return subprocess.CompletedProcess(cmd, 0, "", "")
                if call_idx["n"] == 2:
                    return subprocess.CompletedProcess(cmd, 1, "", "SECRET_VERIFIER_ASSERT_DETAIL_42")
                return subprocess.CompletedProcess(cmd, 0, "", "")

            with (
                patch("amikernel.runner.psycopg.connect", return_value=_FakeConn(state)),
                patch("amikernel.runner.check_thermal_gate", return_value=(False, 40.0)),
                patch("amikernel.runner.compute_host_pressure", return_value=0.0),
                patch("amikernel.runner.ensure_materialized", return_value=("deadbeef", tmp_dir / "gen")),
                patch("amikernel.runner.reserve_budget"),
                patch("amikernel.runner.settle_budget"),
                patch("amikernel.runner.build_provider", return_value=_FakeProvider()),
                patch("amikernel.runner._run_in_bwrap", side_effect=_fake_bwrap),
            ):
                r1 = run_tick(dsn="dbname=fake", state_dir=tmp_dir, provider_mode="replay")
                self.assertEqual(r1["outcome"], "FAILED")
                self.assertIn("skill.helper", prompts[0])
                self.assertIn("gen_readonly", prompts[0])
                self.assertEqual(state["task"]["payload"]["fail_count"], 1)
                self.assertIn("IndexError: list index out of range", state["task"]["payload"]["last_candidate_error"])

                r2 = run_tick(dsn="dbname=fake", state_dir=tmp_dir, provider_mode="replay")
                self.assertEqual(r2["outcome"], "FAILED")
                self.assertIn("IndexError: list index out of range", prompts[1])
                self.assertNotIn("SECRET_VERIFIER_ASSERT_DETAIL_42", state["task"]["payload"]["last_candidate_error"])

                r3 = run_tick(dsn="dbname=fake", state_dir=tmp_dir, provider_mode="replay")
                self.assertEqual(r3["outcome"], "VERIFIED")
                self.assertEqual(state["inserted_skill_exec_lang"], "python3")
                self.assertNotIn("last_candidate_error", state["task"]["payload"])
        finally:
            cleanup_temp_state_dir(tmp_dir)

    def test_live_db_python3_and_opaque_error_isolation(self) -> None:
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
                payload_json = json.dumps({
                    "priority": 99,
                    "spec": "Write {\"ok\": true}",
                    "contract": {"name": "test.py3@v1", "output_schema": {"ok": "bool"}},
                    "input": {},
                })
                cur.execute(
                    """
                    INSERT INTO vgl.nodes (kind, slug, title, status, exec_lang, payload)
                    VALUES ('task', 'test.py3.retry', 'Test python3 retry', 'pending', 'python3', %s::jsonb)
                    RETURNING id
                    """,
                    (payload_json,),
                )
                task_id = cur.fetchone()[0]
                cur.execute(
                    "INSERT INTO vgl.nodes (kind, slug, title, status) VALUES ('verifier', 'ver.test.py3', 'V', 'active') RETURNING id"
                )
                ver_id = cur.fetchone()[0]
                cur.execute(
                    """
                    INSERT INTO vgl.verifier_secrets (verifier_id, verify_code)
                    VALUES (%s, '#!/usr/bin/env bash
echo "SECRET_CANARY_VERIFIER_MSG" >&2
exit 1')
                    """,
                    (ver_id,),
                )
                cur.execute(
                    "INSERT INTO vgl.edges (src_id, dst_id, rel) VALUES (%s, %s, 'VERIFIED_BY')",
                    (task_id, ver_id),
                )
            conn.commit()

            fixture = tmp_dir / "replay.jsonl"
            fixture.write_text(
                json.dumps({"text": "#!/usr/bin/env python3\nimport json, sys\nopen(sys.argv[2], 'w').write('{\"ok\": true}')\n"}) + "\n",
                encoding="utf-8",
                newline="\n",
            )
            os.environ["AMI_REPLAY_FIXTURE"] = str(fixture)
            res = run_tick(dsn=get_test_dsn(), state_dir=tmp_dir, provider_mode="replay")
            self.assertEqual(res["outcome"], "FAILED")
            with conn.cursor() as cur:
                cur.execute("SELECT payload->>'last_candidate_error' FROM vgl.nodes WHERE id = %s", (task_id,))
                err_mem = cur.fetchone()[0] or ""
            self.assertNotIn("SECRET_CANARY_VERIFIER_MSG", err_mem)
        finally:
            os.environ.pop("AMI_REPLAY_FIXTURE", None)
            conn.close()
            cleanup_temp_state_dir(tmp_dir)


if __name__ == "__main__":
    unittest.main()
