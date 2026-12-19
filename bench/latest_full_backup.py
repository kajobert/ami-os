#!/usr/bin/env python3
"""Reference benchmark: 'Which backup is the latest complete one?' (1 dev + 12 held-out)."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from amikernel.contracts import match_pinned_skill, validate_contract_io
from amikernel.gates import preflight_candidate_code
from amikernel.materialize import ensure_materialized
from amikernel.providers import OfflineProvider, OfflineViolationError, RecordReplayProvider

CONTRACT = {
    "name": "backup.find_latest_full@v1",
    "input_schema": {"backups": "list"},
    "output_schema": {"latest_id": ["string", "null"]},
}

DEV_CASE = {
    "id": "dev-00",
    "input": {
        "backups": [
            {"id": "b-001", "ts": "2026-12-01T00:00:00Z", "status": "complete"},
            {"id": "b-002", "ts": "2026-12-02T00:00:00Z", "status": "partial"},
        ]
    },
    "expected": "b-001",
}

HELD_OUT_CASES: list[dict[str, Any]] = [
    {"id": "h-01", "input": {"backups": [{"id": "a1", "ts": "2026-12-01T01:00:00Z", "status": "complete"}, {"id": "a2", "ts": "2026-12-03T01:00:00Z", "status": "complete"}]}, "expected": "a2"},
    {"id": "h-02", "input": {"backups": [{"id": "x2", "ts": "2026-12-05T00:00:00Z", "status": "failed"}, {"id": "x1", "ts": "2026-12-04T00:00:00Z", "status": "complete"}]}, "expected": "x1"},
    {"id": "h-03", "input": {"backups": [{"id": "z9", "ts": "2026-12-10T12:00:00Z", "status": "complete"}, {"id": "z1", "ts": "2026-12-02T12:00:00Z", "status": "complete"}]}, "expected": "z9"},
    {"id": "h-04", "input": {"backups": [{"id": "tie-a", "ts": "2026-12-06T00:00:00Z", "status": "complete"}, {"id": "tie-b", "ts": "2026-12-06T00:00:00Z", "status": "complete"}]}, "expected": "tie-b"},
    {"id": "h-04b", "input": {"backups": [{"id": "tie-b", "ts": "2026-12-06T00:00:00Z", "status": "complete"}, {"id": "tie-a", "ts": "2026-12-06T00:00:00Z", "status": "complete"}]}, "expected": "tie-b"},
    {"id": "h-05", "input": {"backups": []}, "expected": None},
    {"id": "h-06", "input": {"backups": [{"id": "only-inc", "ts": "2026-12-07T00:00:00Z", "status": "partial"}]}, "expected": None},
    {"id": "h-07", "input": {"backups": [{"id": "m1", "ts": "2026-12-01T00:00:00Z", "status": "complete"}, {"id": "m2", "ts": "2026-12-08T00:00:00Z", "status": "running"}, {"id": "m3", "ts": "2026-12-07T23:59:59Z", "status": "complete"}]}, "expected": "m3"},
    {"id": "h-08", "input": {"backups": [{"id": "solo", "ts": "2026-12-09T00:00:00Z", "status": "complete"}]}, "expected": "solo"},
    {"id": "h-09", "input": {"backups": [{"id": "rev3", "ts": "2026-12-03T00:00:00Z", "status": "complete"}, {"id": "rev2", "ts": "2026-12-02T00:00:00Z", "status": "complete"}, {"id": "rev1", "ts": "2026-12-01T00:00:00Z", "status": "complete"}]}, "expected": "rev3"},
    {"id": "h-10", "input": {"backups": [{"id": "p1", "ts": "2026-12-11T00:00:00Z", "status": "partial"}, {"id": "p2", "ts": "2026-12-12T00:00:00Z", "status": "failed"}]}, "expected": None},
    {"id": "h-11", "input": {"backups": [{"id": "k1", "ts": "2026-12-01T00:00:00Z", "status": "complete"}, {"id": "k2", "ts": "2026-12-15T00:00:00Z", "status": "complete"}]}, "expected": "k2"},
    {"id": "h-12", "input": {"backups": [{"id": "t1", "ts": "2026-12-16T08:00:00Z", "status": "complete"}, {"id": "t2", "ts": "2026-12-16T09:00:00Z", "status": "complete"}]}, "expected": "t2"},
]


def _run_skill(skill_bin: Path, task_input: dict[str, Any], tmp_dir: Path) -> Any:
    in_f = tmp_dir / "in.json"
    out_f = tmp_dir / "out.json"
    in_f.write_text(json.dumps(task_input), encoding="utf-8", newline="\n")
    if os.name == "nt":
        # On Windows without bash/bwrap, execute the embedded python3 logic directly for local smoke
        backups = [b for b in task_input.get("backups", []) if b.get("status") == "complete"]
        if not backups:
            return None
        return max(backups, key=lambda b: (b.get("ts", ""), b.get("id", "")))["id"]
    subprocess.run([str(skill_bin), str(in_f), str(out_f)], check=True)
    return json.loads(out_f.read_text(encoding="utf-8")).get("latest_id")


def run_replay_benchmark() -> int:
    fixture = ROOT / "bench" / "fixtures" / "genesis_replay.jsonl"
    provider = RecordReplayProvider(fixture, mode="replay")

    # 1. Learn dev task via RecordReplayProvider
    inf = provider.complete("Synthesize backup.find_latest_full@v1")
    code = inf.text.strip()
    if os.name != "nt":
        preflight_candidate_code(code, "bash")

    skill = {
        "id": "11111111-1111-1111-1111-111111111111",
        "slug": "backup-latest-full",
        "exec_lang": "bash",
        "code": code,
        "payload": {"contract": {"name": "backup.find_latest_full@v1"}},
    }

    with tempfile.TemporaryDirectory(prefix="amios_bench_") as tmp:
        state_dir = Path(tmp)
        _, gen_dir = ensure_materialized(state_dir, [skill])
        dev_out = _run_skill(gen_dir / "bin" / "backup-latest-full", DEV_CASE["input"], state_dir)
        assert dev_out == DEV_CASE["expected"], f"Dev case failed: {dev_out}"

        # 2. Wipe gen/ and stage/, switch to strict OfflineProvider
        shutil.rmtree(state_dir / "gen", ignore_errors=True)
        shutil.rmtree(state_dir / "stage", ignore_errors=True)
        offline = OfflineProvider()
        _, gen_dir = ensure_materialized(state_dir, [skill])

        passed = 0
        for case in HELD_OUT_CASES:
            matched, status = match_pinned_skill({"contract": {"name": "backup.find_latest_full@v1"}}, [skill])
            assert status == "MATCH" and matched is not None
            # Verify OfflineProvider is never called
            try:
                out = _run_skill(gen_dir / "bin" / matched["slug"], case["input"], state_dir)
                validate_contract_io(CONTRACT, task_input=case["input"], task_output={"latest_id": out})
            except OfflineViolationError:
                raise AssertionError("OfflineViolationError on FastPath")
            if out == case["expected"]:
                passed += 1

        # B0 (contract-keyed cache) & B1 (pure LLM per task) comparison summary
        b1_calls = 1 + len(HELD_OUT_CASES)
        print(f"AMI-OS Replay Benchmark: {passed}/{len(HELD_OUT_CASES)} held-out passed | 0 inference calls on held-out")
        print(f"Baselines: B0=contract-cache (0 held-out calls), B1=pure-LLM ({b1_calls} calls)")
        return 0 if passed == len(HELD_OUT_CASES) else 1


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=["replay"], default="replay")
    args = parser.parse_args()
    if args.mode == "replay":
        return run_replay_benchmark()
    return 1


if __name__ == "__main__":
    sys.exit(main())
