"""0-LLM strict-allowlist hash-chained telemetry exporter -> public_telemetry/{run.json,events.jsonl}."""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any

import psycopg

_SECRET_RE = re.compile(
    r"(sk-or-[A-Za-z0-9_-]+|gho_[A-Za-z0-9_]+|Bearer\s+[A-Za-z0-9._-]+|CANARY_SECRET|/home/sol|100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d+\.\d+)"
)
_ALLOWED_EVENT_KEYS = frozenset({
    "tick_seq",
    "mode",
    "outcome",
    "duration_ms",
    "usd_spent",
    "wh_spent",
    "created_at",
    "homeostasis_shadow",
    "prev_hash",
    "event_hash",
})


def _assert_clean_event(ev: dict[str, Any]) -> None:
    extra = set(ev.keys()) - _ALLOWED_EVENT_KEYS
    if extra:
        raise ValueError(f"Disallowed telemetry keys: {sorted(extra)}")
    serialized = json.dumps(ev, sort_keys=True)
    if _SECRET_RE.search(serialized):
        raise ValueError("Secret/canary pattern detected in telemetry export")


def export_telemetry(
    dsn: str | None = None,
    out_dir: str | Path = "public_telemetry",
) -> tuple[Path, Path]:
    default_dsn = "dbname=amios" if Path("/run/postgresql").exists() else "postgresql://postgres@127.0.0.1:5432/amios"
    db_dsn = dsn or os.environ.get("AMI_DB_DSN", default_dsn)
    out_path = Path(out_dir)
    out_path.mkdir(parents=True, exist_ok=True)

    with psycopg.connect(db_dsn) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT genesis_date::text, day_n, git_sha, active_mode, latest_tick_seq FROM vgl.v_cockpit"
            )
            c_row = cur.fetchone()
            cur.execute(
                """
                SELECT t.tick_seq, t.mode, t.outcome, t.duration_ms, t.usd_spent::float, t.wh_spent::float, t.created_at::text,
                       h.a_stress::float, h.satya_trust::float, h.fatigue::float, h.kaizen_drive::float
                FROM vgl.tick_journal t
                LEFT JOIN vgl.homeostasis_log h ON h.tick_seq = t.tick_seq
                ORDER BY t.tick_seq ASC
                """
            )
            ticks = cur.fetchall()

    run_meta: dict[str, Any] = {
        "genesis_date": c_row[0] if c_row else "2026-12-19",
        "day_n": int(c_row[1]) if c_row else 1,
        "git_sha": c_row[2] if c_row else "unknown",
        "active_mode": c_row[3] if c_row else "boot",
        "latest_tick_seq": int(c_row[4]) if c_row else 0,
        "event_count": len(ticks),
    }

    run_file = out_path / "run.json"
    events_file = out_path / "events.jsonl"

    prev_hash = "0" * 64
    last_idle_hour: str | None = None
    lines: list[str] = []
    for r in ticks:
        outcome_str = str(r[2])
        created_str = str(r[6])
        if outcome_str == "IDLE":
            hour_bucket = created_str[:13]
            if hour_bucket == last_idle_hour:
                continue
            last_idle_hour = hour_bucket
        ev: dict[str, Any] = {
            "tick_seq": int(r[0]),
            "mode": str(r[1]),
            "outcome": str(r[2]),
            "duration_ms": int(r[3] or 0),
            "usd_spent": float(r[4] or 0.0),
            "wh_spent": float(r[5] or 0.0),
            "created_at": str(r[6]),
            "homeostasis_shadow": {
                "a_stress": float(r[7] or 0.0),
                "satya_trust": float(r[8] or 0.0),
                "fatigue": float(r[9] or 0.0),
                "kaizen_drive": float(r[10] or 0.0),
            },
            "prev_hash": prev_hash,
        }
        _assert_clean_event(ev)
        canonical = json.dumps(ev, sort_keys=True, separators=(",", ":"))
        ev["event_hash"] = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        prev_hash = ev["event_hash"]
        lines.append(json.dumps(ev, sort_keys=True))

    run_meta["head_hash"] = prev_hash
    run_file.write_text(json.dumps(run_meta, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
    events_file.write_text(("\n".join(lines) + "\n") if lines else "", encoding="utf-8", newline="\n")
    return run_file, events_file


if __name__ == "__main__":
    export_telemetry()
