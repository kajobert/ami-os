"""Test helpers for AMI-OS verification suite."""

from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path
from typing import Any

import psycopg

ROOT = Path(__file__).resolve().parent.parent
SQL_DIR = ROOT / "sql"


def get_test_dsn() -> str:
    return os.environ.get("AMI_DB_DSN", "dbname=amios_test")


def connect_test_db() -> psycopg.Connection[Any]:
    dsn = get_test_dsn()
    return psycopg.connect(dsn)


def reset_and_load_schema(conn: psycopg.Connection[Any]) -> None:
    """Drop and recreate vgl schema from schema.sql, functions.sql, homeostasis_shadow.sql."""
    with conn.cursor() as cur:
        cur.execute("DROP SCHEMA IF EXISTS vgl CASCADE;")
        for fname in ("schema.sql", "functions.sql", "homeostasis_shadow.sql"):
            sql_text = (SQL_DIR / fname).read_text(encoding="utf-8")
            cur.execute(sql_text)
    conn.commit()


def make_temp_state_dir() -> Path:
    """Create a temporary 3-zone state directory (gen/, stage/, data/)."""
    base = Path(tempfile.mkdtemp(prefix="amios_test_"))
    (base / "gen").mkdir(parents=True, exist_ok=True)
    (base / "stage" / "candidate").mkdir(parents=True, exist_ok=True)
    (base / "stage" / "verifier").mkdir(parents=True, exist_ok=True)
    (base / "data").mkdir(parents=True, exist_ok=True)
    return base


def cleanup_temp_state_dir(path: Path) -> None:
    shutil.rmtree(path, ignore_errors=True)
