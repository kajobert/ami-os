# Experiment Log

All entries are indexed by No-SemVer Genesis coordinates: `(Genesis 2026-12-19, UTC timestamp, Day N, tick_seq, git_sha)`.

## Clean Genesis 2026-12-19

- **Coordinates:** `(Genesis 2026-12-19, 2026-12-19T00:00:00Z, Day 0, tick_seq=0, git_sha=TBD)`
- **Target:** Baseline verification of `amikernel/`, `sql/`, `tests/`, and `bench/latest_full_backup.py --mode replay`.
- **Expected Outcome:**
  - `scripts/check_sloc.py` passes (`SLOC <= 3,690`, zero `AIOS` self-naming).
  - Unit tests pass.
  - Replay benchmark solves 1 dev + 12 held-out cases with 0 inference calls.
- **Observed Result:** _Pending first CI / VM run._

## Clean Genesis 2026-12-19 (Legion Go, Debian 13, PostgreSQL 17 + pgvector)

- **Coordinates:** `(Genesis 2026-12-19, 2026-12-19T15:10:31Z, Day 1, tick_seq=39)`
- **Kernel SLOC:** `1,901 / 3,690` pure SLOC (`amikernel/`, `sql/schema.sql`, `sql/functions.sql`, `sql/homeostasis_shadow.sql`, `systemd/`, `scripts/bootstrap.sh`)
- **Boot & Synthesis:** `11/11` Genesis tasks (`boot.01..10` + `seed.bench.latest_full_backup`) crystallized into `11` verified skills at total cost `$0.001079` USD.
- **Append-Only Rewind:** Verified `vgl.rewind_to_tick(12)` -> `rewind_tick_seq=27`, `compensated_mutations=28`, zero history deletion.
- **Falsifiable Offline Drill:** Wiped `/var/lib/ami-os/gen/*` and `/var/lib/ami-os/stage/*`, disconnected all LLM providers (`AMI_PROVIDER_MODE=offline`), injected `12` post-freeze held-out `backup.find_latest_full@v1` tasks -> `<1s` DB-first rematerialization, **`12/12` `VERIFIED` (`fastpath: true`)**, **`0` inference calls**, **`$0.000000` delta cost**, `reuse_count = 12`.
- **Telemetry:** `public_telemetry/run.json` + `events.jsonl` (`40` hash-chained events, `head_hash=32017eeb48df29f4044703b4179c5ea906ec6e4049bb9aecee3b7447f0fa2fb4`).

## Day 2 Live Reliability Fix (2026-12-20, Legion Go)

- **Incident:** After ~26h of `sleep` (`tick_seq=107`), `a_stress` decayed to subnormal `REAL` (`3e-45`), causing `NumericValueOutOfRange: value out of range: underflow` in `vgl.compute_homeostasis_shadow`. Failed ticks also leaked `stage/tick-*` directories.
- **Fix:** Added `vgl.clamp_unit_real` (`1e-9` deadband) and `GREATEST(-50.0, ...)` exponent guards in `sql/homeostasis_shadow.sql` and `sql/functions.sql`, `try/finally` stage cleanup + real `compute_host_pressure` + 6h selection-pressure GC + `eligible_after`/`DEPENDS_ON` gating in `amikernel/runner.py` & `amikernel/gates.py`, and regression tests in `tests/test_06_db_decay_rewind_budget.py`.

## Day 2–3 School Wave 1 Graduation (2026-12-20–21, Legion Go)

- **Coordinates:** `(Genesis 2026-12-19, 2026-12-21T09:42:00Z, Day 3, tick_seq=211, git_sha=299d4da)`
- **Curriculum (`sql/seeds/school_wave1.sql`):** All `8/8` Wave 1 tasks (`school.c1.*`, `school.c2.*`, `school.c3.*`) reached `VERIFIED` (`verified_skills = 16`, `pending_tasks = 0`), including nocturnal held-out prompt/shell/SQLi injection variants (`#196`, `#202`) and final 0-token `vgl-call` composition `#207` (`school.c3.final_graduation_digest`).
- **Cumulative Cost & Reliability:** Total 3-day spend across `143` journaled ticks (`25` LLM ticks, `22` 0-token FastPath ticks) was `$0.013775` USD. Periodic 6h `0-token drive` re-verifications (`#199`, `#208`) and hourly `sleep` heartbeats ran cleanly.

## Day 3 Wave 2 Launch: `vector(369)` + `Qwen3-Embedding-0.6B` + `mode='dream'` (2026-12-21, Legion Go)

- **Coordinates:** `(Genesis 2026-12-19, 2026-12-21T11:20:00Z, Day 3, tick_seq=213)`
- **Kernel SLOC:** `2,800 / 3,690` pure SLOC (`31/31` unit & integration tests passing on `amios_test`, `13/13` replay benchmark passing).
- **Local Semantic Retina:** Deployed `Qwen3-Embedding-0.6B-Q8_0.gguf` via `llama-server` (`ami-os-embed.service` on `127.0.0.1:8081`, ~30 ms latency), migrated `vgl.nodes.embedding` to `vector(369)` with HNSW index, backfilled `84/84` existing nodes, fixed `CALLS_SKILL` self-edge loop, and added `teacher_model`/`paradigm` birth-certificate metadata + `mode='dream'` (max 1x/24h, 0-token offline consolidation).
- **Wave 2 (`sql/seeds/school_wave2.sql`):** Seeded Classes 4–6 (`7` tasks); first task `school.c4.metric_series_rollup` (`#213`) verified live (`$0.001740`, `openai/gpt-5.4-mini`, `verified_skills = 17`, `pending_tasks = 6`).
