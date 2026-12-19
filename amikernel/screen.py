#!/usr/bin/env python3
"""Passive tty1 cockpit & ambient clock for AMI-OS."""

from __future__ import annotations

import argparse
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
import psycopg

_FONT = {
    "0": (" ### ", "#   #", "#   #", "#   #", "#   #", "#   #", " ### "),
    "1": ("  #  ", " ##  ", "  #  ", "  #  ", "  #  ", "  #  ", "#####"),
    "2": (" ### ", "#   #", "    #", "   # ", "  #  ", " #   ", "#####"),
    "3": ("#### ", "    #", "    #", " ### ", "    #", "    #", "#### "),
    "4": ("#   #", "#   #", "#   #", "#####", "    #", "    #", "    #"),
    "5": ("#####", "#    ", "#    ", "#### ", "    #", "    #", "#### "),
    "6": (" ### ", "#    ", "#    ", "#### ", "#   #", "#   #", " ### "),
    "7": ("#####", "    #", "   # ", "  #  ", " #   ", " #   ", " #   "),
    "8": (" ### ", "#   #", "#   #", " ### ", "#   #", "#   #", " ### "),
    "9": (" ### ", "#   #", "#   #", " ####", "    #", "    #", " ### "),
    ":": ("     ", "  #  ", "  #  ", "     ", "  #  ", "  #  ", "     "),
}


def _big_clock(hhmm: str) -> list[str]:
    return [
        "  ".join("".join("#" if ch == "#" else " " for ch in _FONT[d][y]) for d in hhmm)
        for y in range(7)
    ]


def render_cockpit(dsn: str | None = None) -> str:
    default_dsn = "dbname=amios user=amios_viewer" if Path("/run/postgresql").exists() else "postgresql://postgres@127.0.0.1:5432/amios"
    db_dsn = dsn or os.environ.get("AMI_DB_DSN", default_dsn)
    now_utc = datetime.now(timezone.utc)
    night = now_utc.hour >= 19 or now_utc.hour < 7
    c_dim, c_acc, c_ok, c_clk, c_rst = (
        ("\033[90m", "\033[37m", "\033[32m", "\033[2;36m", "\033[0m")
        if night
        else ("\033[2;37m", "\033[1;37m", "\033[1;92m", "\033[1;96m", "\033[0m")
    )

    with psycopg.connect(db_dsn) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT genesis_date, day_n, latest_tick_seq, git_sha,
                       active_mode, thermal_throttled, pending_tasks, verified_skills,
                       usd_today
                FROM vgl.v_cockpit
                """
            )
            row = cur.fetchone()
            cur.execute("SELECT a_stress, satya_trust, fatigue, kaizen_drive FROM vgl.v_homeostasis_latest")
            ask = cur.fetchone()
            cur.execute(
                """
                SELECT tick_seq, mode, outcome, duration_ms, usd_spent, created_at
                FROM vgl.v_recent_ticks
                WHERE outcome <> 'IDLE'
                LIMIT 6
                """
            )
            ticks = cur.fetchall()

    if not row:
        return "AMI OS Cockpit: no kernel_state\n"

    genesis_date, day_n, tick_seq, git_sha, mode, throttled, pending, skills, usd = row
    therm = "THROTTLED" if throttled else "OK"
    lines = [
        f"{c_acc}AMI OS (VGL){c_rst} | Genesis {genesis_date} | Day {day_n} | MODE: {c_ok}{mode}{c_rst} | SEQ: #{tick_seq} | sha={git_sha} | {now_utc.strftime('%Y-%m-%d %H:%M:%S UTC')}",
        f"{c_acc}SKILLS:{c_rst} {skills} | {c_acc}PENDING:{c_rst} {pending} | {c_acc}BUDGET:{c_rst} ${float(usd):.6f} / $1.00 | {c_acc}THERMAL:{c_rst} {therm}",
    ]
    if ask:
        lines.append(
            f"{c_acc}ASK SHADOW:{c_rst} A_stress={float(ask[0]):.4f} | Satya={float(ask[1]):.4f} | Fatigue={float(ask[2]):.4f} | Kaizen={float(ask[3]):.4f}"
        )
    lines.append(f"{c_dim}{'=' * 96}{c_rst}")
    for cl in _big_clock(now_utc.strftime("%H:%M")):
        lines.append(f"    {c_clk}{cl}{c_rst}")
    lines.append(f"{c_dim}{'=' * 96}{c_rst}")
    lines.append(f"{c_acc}RECENT NON-IDLE TICKS:{c_rst}")
    for t in ticks:
        ts = t[5].strftime("%H:%M:%S") if hasattr(t[5], "strftime") else str(t[5])[11:19]
        lines.append(f"  #{t[0]:<4} {ts}  {t[1]:<8} {t[2]:<10} {int(t[3] or 0):>5}ms  ${float(t[4] or 0.0):.6f}")
    return "\n".join(lines) + "\n"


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
