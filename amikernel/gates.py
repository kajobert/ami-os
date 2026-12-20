"""Safety gates: budget reservation/settlement, thermal hysteresis, candidate preflight."""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any


class BudgetExceededError(RuntimeError):
    """Raised when daily or per-tick budget limit would be exceeded."""


class ThermalThrottledError(RuntimeError):
    """Raised when host temperature exceeds thermal gate."""


class PreflightError(ValueError):
    """Raised when candidate code fails preflight checks."""


def reserve_budget(
    conn: Any,
    request_id: str,
    resource: str,
    amount: float,
    tick_seq: int | None = None,
    scope: str = "tick",
) -> None:
    """Atomically reserve budget using FOR UPDATE on budget_limits."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT daily_limit, per_tick_limit FROM vgl.budget_limits WHERE resource = %s FOR UPDATE",
            (resource,),
        )
        row = cur.fetchone()
        if not row:
            raise BudgetExceededError(f"Unknown budget resource: {resource}")
        daily_limit, per_tick_limit = float(row[0]), float(row[1])
        if amount > per_tick_limit:
            raise BudgetExceededError(
                f"{resource} reserve {amount} exceeds per_tick_limit {per_tick_limit}"
            )

        cur.execute(
            """
            SELECT COALESCE(SUM(COALESCE(actual, reserved)), 0)
            FROM vgl.budget_ledger
            WHERE day_utc = (now() AT TIME ZONE 'UTC')::DATE
              AND resource = %s
              AND status IN ('RESERVED', 'SETTLED', 'UNKNOWN')
            """,
            (resource,),
        )
        used_today = float(cur.fetchone()[0])
        if used_today + amount > daily_limit:
            raise BudgetExceededError(
                f"{resource} reserve {amount} + used {used_today} exceeds daily_limit {daily_limit}"
            )

        cur.execute(
            """
            INSERT INTO vgl.budget_ledger (request_id, tick_seq, scope, resource, reserved, status)
            VALUES (%s, %s, %s, %s, %s, 'RESERVED')
            ON CONFLICT (request_id) DO NOTHING
            """,
            (request_id, tick_seq, scope, resource, amount),
        )


def settle_budget(
    conn: Any,
    request_id: str,
    actual: float | None,
    tokens_in: int = 0,
    tokens_out: int = 0,
    status: str = "SETTLED",
) -> None:
    """Midnight-safe settlement by request_id (updates existing ledger row regardless of day_utc)."""
    if status not in ("SETTLED", "CANCELLED", "UNKNOWN"):
        raise ValueError(f"Invalid settle status: {status}")
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE vgl.budget_ledger
            SET actual = %s,
                tokens_in = %s,
                tokens_out = %s,
                status = %s,
                settled_at = now()
            WHERE request_id = %s
            """,
            (actual, tokens_in, tokens_out, status, request_id),
        )


def read_max_thermal_c() -> float | None:
    """Read max temperature in Celsius from /sys/class/thermal/thermal_zone*/temp."""
    temps: list[float] = []
    for p in Path("/sys/class/thermal").glob("thermal_zone*/temp"):
        try:
            raw = p.read_text(encoding="utf-8").strip()
            temps.append(int(raw) / 1000.0)
        except (OSError, ValueError):
            continue
    return max(temps) if temps else None


def check_thermal_gate(
    conn: Any,
    temp_c: float | None = None,
    high_c: float = 85.0,
    low_c: float = 78.0,
) -> tuple[bool, float | None]:
    """Check thermal gate with 85C/78C hysteresis. Returns (throttled, temp_c)."""
    if temp_c is None:
        temp_c = read_max_thermal_c()

    with conn.cursor() as cur:
        cur.execute("SELECT thermal_throttled FROM vgl.kernel_state WHERE id = 1")
        row = cur.fetchone()
        currently_throttled = bool(row[0]) if row else False

    new_throttled = currently_throttled
    if temp_c is not None:
        if currently_throttled:
            if temp_c <= low_c:
                new_throttled = False
        else:
            if temp_c >= high_c:
                new_throttled = True

    if new_throttled != currently_throttled:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE vgl.kernel_state SET thermal_throttled = %s, updated_at = now() WHERE id = 1",
                (new_throttled,),
            )

    return new_throttled, temp_c


def compute_host_pressure(state_dir: Path | None = None, temp_c: float | None = None) -> float:
    """Return normalized max(thermal, disk, RAM) pressure in [0.0, 1.0]."""
    p_therm = 0.0 if temp_c is None else max(0.0, min(1.0, (temp_c - 65.0) / 20.0))

    p_disk = 0.0
    if state_dir is not None and state_dir.exists():
        try:
            du = shutil.disk_usage(state_dir)
            used_ratio = du.used / du.total if du.total else 0.0
            p_disk = max(0.0, min(1.0, (used_ratio - 0.80) / 0.15))
        except OSError:
            pass

    p_ram = 0.0
    meminfo = Path("/proc/meminfo")
    if meminfo.exists():
        try:
            vals: dict[str, int] = {}
            for line in meminfo.read_text(encoding="utf-8", errors="replace").splitlines():
                parts = line.split(":", 1)
                if len(parts) == 2 and parts[0] in ("MemTotal", "MemAvailable"):
                    vals[parts[0]] = int(parts[1].strip().split()[0])
            total = vals.get("MemTotal", 0)
            avail = vals.get("MemAvailable", total)
            if total > 0:
                ram_ratio = 1.0 - (avail / total)
                p_ram = max(0.0, min(1.0, (ram_ratio - 0.80) / 0.15))
        except (OSError, ValueError, IndexError):
            pass

    return round(min(1.0, max(0.0, p_therm, p_disk, p_ram)), 4)


def preflight_candidate_code(code: str, exec_lang: str = "bash") -> str:
    """Validate candidate code before execution (length, shebang, bash -n / py_compile)."""
    if not code or not code.strip():
        raise PreflightError("Candidate code is empty")
    if len(code) > 4000:
        raise PreflightError(f"Candidate code exceeds 4000 chars ({len(code)})")
    first_line = code.lstrip().splitlines()[0].strip()
    if not first_line.startswith("#!"):
        raise PreflightError("Candidate code must start with a shebang (#!)")

    if exec_lang not in ("bash", "python3"):
        raise PreflightError(f"Unsupported exec_lang: {exec_lang}")

    if exec_lang == "python3":
        if "python3" not in first_line:
            raise PreflightError("python3 candidate must use a python3 shebang")
        lang = "python3"
    else:
        if "python3" in first_line:
            lang = "python3"
        elif "bash" in first_line or "/sh" in first_line:
            lang = "bash"
        else:
            raise PreflightError(f"Unsupported shebang: {first_line}")

    if lang == "bash":
        with tempfile.NamedTemporaryFile("w", suffix=".sh", delete=False, encoding="utf-8") as tf:
            tf.write(code)
            tf_path = tf.name
        try:
            res = subprocess.run(
                ["bash", "-n", tf_path],
                capture_output=True,
                text=True,
                timeout=5,
            )
            if res.returncode != 0:
                raise PreflightError(f"bash -n failed: {res.stderr.strip()}")
        finally:
            Path(tf_path).unlink(missing_ok=True)
    else:
        cmd_py = shutil.which("python3") or sys.executable
        with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False, encoding="utf-8") as tf:
            tf.write(code)
            tf_path = tf.name
        try:
            res = subprocess.run(
                [cmd_py, "-m", "py_compile", tf_path],
                capture_output=True,
                text=True,
                timeout=5,
            )
            if res.returncode != 0:
                raise PreflightError(f"py_compile failed: {(res.stderr or res.stdout).strip()}")
        finally:
            Path(tf_path).unlink(missing_ok=True)
            pycache = Path(tf_path).parent / "__pycache__"
            if pycache.exists():
                shutil.rmtree(pycache, ignore_errors=True)

    return lang
