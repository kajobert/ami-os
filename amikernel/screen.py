#!/usr/bin/env python3
"""Passive tty1 cockpit for AMI-OS."""

from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path
import psycopg


def render_cockpit(dsn: str | None = None) -> str:
    default_dsn = "dbname=amios user=amios_viewer" if Path("/run/postgresql").exists() else "postgresql://postgres@127.0.0.1:5432/amios"
    db_dsn = dsn or os.environ.get("AMI_DB_DSN", default_dsn)
    with psycopg.connect(db_dsn) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT db_name, genesis_date, day_n, latest_tick_seq, git_sha,
                       active_mode, thermal_throttled, pending_tasks, verified_skills,
                       usd_today, wh_today
                FROM vgl.v_cockpit
                """
            )
            row = cur.fetchone()
    if not row:
        return "AMI-OS Cockpit: no kernel_state"

    (
        db_name, genesis_date, day_n, tick_seq, git_sha,
        mode, throttled, pending, skills, usd, wh,
    ) = row
    utc_now = time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime())
    return (
        f"AMI-OS Cockpit [{db_name}]\n"
        f"(Genesis {genesis_date}, {utc_now}, Day {day_n}, tick_seq={tick_seq}, git_sha={git_sha})\n"
        f"mode={mode} | thermal_throttled={throttled} | pending={pending} | skills={skills}\n"
        f"budget_today: usd={usd} | wh={wh}\n"
    )


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--watch", action="store_true")
    ap.add_argument("--once", action="store_true")
    args = ap.parse_args()
    if args.watch and not args.once:
        try:
            while True:
                sys.stdout.write("\033[H\033[2J" + render_cockpit())
                sys.stdout.flush()
                time.sleep(5)
        except KeyboardInterrupt:
            pass
    else:
        print(render_cockpit(), end="")
