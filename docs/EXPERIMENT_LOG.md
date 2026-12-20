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
