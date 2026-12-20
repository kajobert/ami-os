"""AMI-OS Kernel Runner: 0-token FastPath, 3-zone bwrap, opaque verifier, DAG & shadow."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any

import psycopg

from .contracts import ContractValidationError, match_pinned_skill, validate_contract_io
from .gates import (
    BudgetExceededError,
    PreflightError,
    check_thermal_gate,
    compute_host_pressure,
    preflight_candidate_code,
    reserve_budget,
    settle_budget,
)
from .materialize import ensure_materialized
from .providers import OfflineViolationError, build_provider


def get_db_dsn() -> str:
    if "AMI_DB_DSN" in os.environ:
        return os.environ["AMI_DB_DSN"]
    if Path("/run/postgresql").exists():
        return "dbname=amios"
    return "postgresql://postgres@127.0.0.1:5432/amios"


def get_state_dir() -> Path:
    return Path(os.environ.get("AMI_STATE_DIR", "/var/lib/ami-os"))


def _fetch_verified_skills(conn: psycopg.Connection) -> list[dict[str, Any]]:
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT id, slug, title, code, exec_lang, payload
            FROM vgl.nodes
            WHERE kind = 'skill' AND status = 'verified'
            ORDER BY created_at ASC
            """
        )
        rows = cur.fetchall()
    return [
        {
            "id": str(r[0]),
            "slug": r[1],
            "title": r[2],
            "code": r[3],
            "exec_lang": r[4],
            "payload": r[5] or {},
        }
        for r in rows
    ]


def _fetch_next_task(conn: psycopg.Connection) -> dict[str, Any] | None:
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT n.id, n.slug, n.title, n.exec_lang, n.payload
            FROM vgl.nodes n
            WHERE n.kind = 'task'
              AND n.status IN ('pending', 'failed')
              AND COALESCE((n.payload->>'fail_count')::int, 0) < 3
              AND (
                  n.payload->>'eligible_after' IS NULL
                  OR (n.payload->>'eligible_after')::timestamptz <= now()
              )
              AND NOT EXISTS (
                  SELECT 1 FROM vgl.edges e
                  JOIN vgl.nodes dep ON dep.id = e.dst_id
                  WHERE e.src_id = n.id
                    AND e.rel = 'DEPENDS_ON'
                    AND dep.status <> 'verified'
              )
            ORDER BY COALESCE((n.payload->>'priority')::int, 50) DESC, n.created_at ASC
            LIMIT 1
            """
        )
        row = cur.fetchone()
    if not row:
        return None
    return {
        "id": str(row[0]),
        "slug": row[1],
        "title": row[2],
        "exec_lang": row[3],
        "payload": row[4] or {},
    }


def _fetch_opaque_verifier(conn: psycopg.Connection, task_id: str) -> tuple[str | None, str | None]:
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT vs.verifier_id::text, vs.verify_code
            FROM vgl.edges e
            JOIN vgl.verifier_secrets vs ON vs.verifier_id = e.dst_id
            WHERE e.src_id = %s::uuid AND e.rel = 'VERIFIED_BY'
            LIMIT 1
            """,
            (task_id,),
        )
        row = cur.fetchone()
    return (row[0], row[1]) if row else (None, None)


def _run_in_bwrap(
    gen_dir: Path,
    stage_dir: Path,
    data_dir: Path,
    cmd: list[str],
    zone: str = "candidate",
    env_extra: dict[str, str] | None = None,
    timeout_s: int = 30,
) -> subprocess.CompletedProcess[str]:
    """Execute command inside 3-zone bwrap sandbox."""
    cand_dir = stage_dir / "candidate"
    ver_dir = stage_dir / "verifier"
    cand_dir.mkdir(parents=True, exist_ok=True)
    ver_dir.mkdir(parents=True, exist_ok=True)
    data_dir.mkdir(parents=True, exist_ok=True)

    bwrap_cmd = [
        "bwrap",
        "--unshare-all",
        "--die-with-parent",
        "--ro-bind", "/usr", "/usr",
        "--ro-bind", "/bin", "/bin",
        "--ro-bind", "/lib", "/lib",
        "--ro-bind-try", "/lib64", "/lib64",
        "--ro-bind", "/etc", "/etc",
        "--proc", "/proc",
        "--dev", "/dev",
        "--tmpfs", "/tmp",
        "--ro-bind", str(gen_dir), "/gen",
        "--bind", str(data_dir), "/data",
    ]
    if zone == "candidate":
        bwrap_cmd += ["--bind", str(cand_dir), "/stage/candidate"]
    else:
        bwrap_cmd += [
            "--ro-bind", str(cand_dir), "/stage/candidate",
            "--bind", str(ver_dir), "/stage/verifier",
        ]

    env = {
        "PATH": "/gen/bin:/usr/local/bin:/usr/bin:/bin",
        "HOME": "/tmp",
        "AMI_STAGE": f"/stage/{zone}",
    }
    if env_extra:
        env.update(env_extra)

    return subprocess.run(
        bwrap_cmd + ["--"] + cmd,
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout_s,
    )


def _record_calls_skill_dag(
    conn: psycopg.Connection,
    caller_skill_id: str,
    trace_file: Path,
) -> None:
    if not trace_file.exists():
        return
    called_slugs: set[str] = set()
    for line in trace_file.read_text(encoding="utf-8").splitlines():
        if line.strip():
            try:
                called_slugs.add(json.loads(line)["skill"])
            except (json.JSONDecodeError, KeyError):
                continue
    if not called_slugs:
        return
    with conn.cursor() as cur:
        for slug in called_slugs:
            cur.execute(
                "SELECT id FROM vgl.nodes WHERE kind = 'skill' AND slug = %s",
                (slug,),
            )
            row = cur.fetchone()
            if row:
                callee_id = str(row[0])
                cur.execute(
                    """
                    INSERT INTO vgl.edges (src_id, dst_id, rel)
                    VALUES (%s::uuid, %s::uuid, 'CALLS_SKILL')
                    ON CONFLICT (src_id, dst_id, rel) DO UPDATE SET last_used_at = now()
                    """,
                    (caller_skill_id, callee_id),
                )
                if callee_id != caller_skill_id:
                    cur.execute(
                        """
                        UPDATE vgl.nodes
                        SET payload = jsonb_set(
                                payload,
                                '{reuse_count}',
                                to_jsonb(COALESCE((payload->>'reuse_count')::int, 0) + 1)
                            ),
                            last_used_at = now(),
                            updated_at = now()
                        WHERE id = %s::uuid
                        """,
                        (callee_id,),
                    )


def _reverify_oldest_skill(
    conn: psycopg.Connection,
    gen_dir: Path,
    stage_root: Path,
    data_dir: Path,
    host_p: float,
    t0: float,
) -> dict[str, Any] | None:
    """Run 0-token periodic bwrap re-verification on the stalest verified skill (max 1x/6h)."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT 1 FROM vgl.tick_journal WHERE mode = 'drive' AND created_at >= now() - interval '6 hours' LIMIT 1"
        )
        if cur.fetchone():
            return None
        cur.execute(
            """
            SELECT s.id::text, s.slug, t.id::text, t.payload
            FROM vgl.nodes s
            JOIN vgl.edges e ON e.dst_id = s.id AND e.rel = 'SOLVED_BY'
            JOIN vgl.nodes t ON t.id = e.src_id AND t.kind = 'task'
            WHERE s.kind = 'skill'
              AND s.status = 'verified'
              AND s.last_used_at <= now() - interval '12 hours'
            ORDER BY s.last_used_at ASC, t.created_at ASC
            LIMIT 1
            """
        )
        row = cur.fetchone()
    if not row:
        return None

    skill_id, skill_slug, src_task_id, src_payload = row[0], row[1], row[2], row[3] or {}
    cand_dir = stage_root / "candidate"
    cand_dir.mkdir(parents=True, exist_ok=True)
    (cand_dir / "in.json").write_text(
        json.dumps(src_payload.get("input", {})), encoding="utf-8", newline="\n"
    )
    res = _run_in_bwrap(
        gen_dir,
        stage_root,
        data_dir,
        ["/gen/bin/vgl-call", skill_slug, "/stage/candidate/in.json", "/stage/candidate/out.json"],
        zone="candidate",
        env_extra={"AMI_CALL_TRACE_FILE": "/stage/candidate/call_trace.jsonl"},
    )
    out_file = cand_dir / "out.json"
    verified = False
    verify_err = ""
    if res.returncode == 0 and out_file.exists():
        try:
            out_data = json.loads(out_file.read_text(encoding="utf-8"))
            validate_contract_io(src_payload.get("contract"), task_output=out_data)
            _, verify_code = _fetch_opaque_verifier(conn, src_task_id)
            if verify_code:
                ver_script = stage_root / "verifier" / "verify.sh"
                ver_script.parent.mkdir(parents=True, exist_ok=True)
                ver_script.write_text(verify_code, encoding="utf-8", newline="\n")
                os.chmod(ver_script, 0o555)
                vres = _run_in_bwrap(
                    gen_dir,
                    stage_root,
                    data_dir,
                    ["/stage/verifier/verify.sh"],
                    zone="verifier",
                )
                verified = vres.returncode == 0
                if not verified:
                    verify_err = vres.stderr.strip()
            else:
                verified = True
        except (json.JSONDecodeError, ContractValidationError) as exc:
            verify_err = str(exc)
    else:
        verify_err = res.stderr.strip() or f"Skill exited {res.returncode}"

    outcome = "VERIFIED" if verified else "FAILED"
    duration_ms = int((time.monotonic() - t0) * 1000)
    with conn.cursor() as cur:
        cur.execute("SELECT nextval('vgl.tick_journal_tick_seq_seq')")
        tick_seq = cur.fetchone()[0]
        cur.execute("SELECT set_config('vgl.current_tick_seq', %s, true)", (str(tick_seq),))
        cur.execute("UPDATE vgl.kernel_state SET active_mode = 'drive', last_tick_at = now() WHERE id = 1")
        cur.execute("UPDATE vgl.nodes SET last_used_at = now(), updated_at = now() WHERE id = %s::uuid", (skill_id,))
        cur.execute(
            """
            INSERT INTO vgl.tick_journal (tick_seq, mode, task_id, skill_id, outcome, summary, duration_ms, usd_spent, wh_spent)
            VALUES (%s, 'drive', %s::uuid, %s::uuid, %s, %s, %s, 0, 0)
            """,
            (
                tick_seq,
                src_task_id,
                skill_id,
                outcome,
                f"0-token re-verify {skill_slug}" if verified else f"Re-verify failed {skill_slug}: {verify_err[:300]}",
                duration_ms,
            ),
        )
        cur.execute("SELECT vgl.compute_homeostasis_shadow(%s::bigint, %s::real)", (tick_seq, host_p))
    conn.commit()
    return {"tick_seq": tick_seq, "mode": "drive", "outcome": outcome, "skill": skill_slug}


def run_tick(
    dsn: str | None = None,
    state_dir: Path | None = None,
    provider_mode: str | None = None,
) -> dict[str, Any]:
    """Execute one deterministic AMI-OS kernel tick."""
    t0 = time.monotonic()
    db_dsn = dsn or get_db_dsn()
    s_dir = state_dir or get_state_dir()
    data_dir = s_dir / "data"
    stage_root = s_dir / "stage" / f"tick-{uuid.uuid4().hex[:12]}"
    stage_root.mkdir(parents=True, exist_ok=True)
    try:
        with psycopg.connect(db_dsn) as conn:
            conn.autocommit = False

            # 1. Thermal gate
            throttled, temp_c = check_thermal_gate(conn)
            host_p = compute_host_pressure(s_dir, temp_c)
            if throttled:
                with conn.cursor() as cur:
                    cur.execute(
                        "UPDATE vgl.kernel_state SET active_mode = 'thermal_paused', last_tick_at = now() WHERE id = 1"
                    )
                    cur.execute(
                        "INSERT INTO vgl.tick_journal (mode, outcome, summary) VALUES ('thermal_paused', 'BLOCKED', %s) RETURNING tick_seq",
                        (f"Thermal gate active ({temp_c}C)",),
                    )
                    tick_seq = cur.fetchone()[0]
                conn.commit()
                return {"tick_seq": tick_seq, "outcome": "BLOCKED", "reason": "thermal_paused"}

            # 2. Materialize verified skills (<1s wipe recovery)
            verified_skills = _fetch_verified_skills(conn)
            manifest_hash, gen_dir = ensure_materialized(s_dir, verified_skills)
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE vgl.kernel_state SET active_generation_hash = %s, last_tick_at = now() WHERE id = 1",
                    (manifest_hash,),
                )

            # 3. Pick next pending task
            task = _fetch_next_task(conn)
            if not task:
                drive_res = _reverify_oldest_skill(conn, gen_dir, stage_root, data_dir, host_p, t0)
                if drive_res is not None:
                    return drive_res
                with conn.cursor() as cur:
                    cur.execute(
                        "UPDATE vgl.kernel_state SET active_mode = 'sleep', last_tick_at = now() WHERE id = 1"
                    )
                    cur.execute(
                        """
                        SELECT 1 FROM vgl.tick_journal
                        WHERE outcome = 'IDLE' AND created_at >= now() - interval '1 hour'
                        LIMIT 1
                        """
                    )
                    recent_idle = cur.fetchone()
                    if recent_idle:
                        cur.execute("SELECT COALESCE(max(tick_seq), 0) FROM vgl.tick_journal")
                        tick_seq = cur.fetchone()[0]
                        conn.commit()
                        return {"tick_seq": tick_seq, "outcome": "IDLE_SKIPPED"}
                    cur.execute(
                        "INSERT INTO vgl.tick_journal (mode, outcome, summary) VALUES ('sleep', 'IDLE', 'Hourly heartbeat') RETURNING tick_seq"
                    )
                    tick_seq = cur.fetchone()[0]
                    cur.execute("SELECT vgl.compute_homeostasis_shadow(%s::bigint, %s::real)", (tick_seq, host_p))
                    cur.execute(
                        "SELECT 1 FROM vgl.kernel_state WHERE id = 1 AND (last_gc_at IS NULL OR last_gc_at <= now() - interval '6 hours')"
                    )
                    if cur.fetchone():
                        cur.execute("SELECT vgl.apply_selection_pressure(72.0, 0.05)")
                conn.commit()
                return {"tick_seq": tick_seq, "outcome": "IDLE"}

            task_id = task["id"]
            task_payload = task["payload"]
            contract = task_payload.get("contract")
            task_input = task_payload.get("input", {})

            # 4. 0-token Offline FastPath BEFORE any LLM/Kormidlo/embedding call
            matched_skill, match_status = match_pinned_skill(task_payload, verified_skills)
            cand_dir = stage_root / "candidate"
            cand_dir.mkdir(parents=True, exist_ok=True)
            (cand_dir / "in.json").write_text(json.dumps(task_input), encoding="utf-8", newline="\n")
            trace_file = cand_dir / "call_trace.jsonl"

            used_skill_id: str | None = None
            cand_code: str | None = None
            resolved_lang = "bash"
            preflight_err: str | None = None
            usd_spent = 0.0
            wh_spent = 0.0

            if match_status == "MATCH" and matched_skill is not None:
                used_skill_id = matched_skill["id"]
                slug = matched_skill["slug"]
                res = _run_in_bwrap(
                    gen_dir,
                    stage_root,
                    data_dir,
                    ["/gen/bin/vgl-call", slug, "/stage/candidate/in.json", "/stage/candidate/out.json"],
                    zone="candidate",
                    env_extra={"AMI_CALL_TRACE_FILE": "/stage/candidate/call_trace.jsonl"},
                )
            else:
                # 5. LLM Synthesis Path (budget-gated, opaque verifier)
                req_id = f"tick-{uuid.uuid4().hex}"
                try:
                    reserve_budget(conn, req_id, "usd", 0.05)
                except BudgetExceededError as exc:
                    with conn.cursor() as cur:
                        cur.execute("UPDATE vgl.kernel_state SET active_mode = 'budget_halted' WHERE id = 1")
                        cur.execute(
                            "INSERT INTO vgl.tick_journal (mode, task_id, outcome, summary) VALUES ('budget_halted', %s::uuid, 'BLOCKED', %s) RETURNING tick_seq",
                            (task_id, str(exc)),
                        )
                        tick_seq = cur.fetchone()[0]
                    conn.commit()
                    return {"tick_seq": tick_seq, "outcome": "BLOCKED", "reason": "budget_halted"}

                req_lang = (task.get("exec_lang") or task_payload.get("exec_lang") or "bash").strip().lower()
                if req_lang not in ("bash", "python3"):
                    req_lang = "bash"
                fail_count = int(task_payload.get("fail_count") or 0)
                last_err = str(task_payload.get("last_candidate_error") or "").strip()
                retry_hint = (
                    f"Previous attempt ({fail_count}/3) failed with candidate error:\n{last_err[:600]}\n"
                    "Fix the root cause and avoid repeating this failure.\n"
                ) if (fail_count > 0 and last_err) else ""
                if req_lang == "python3":
                    io_hint = (
                        "Input file: sys.argv[1] (/stage/candidate/in.json)\n"
                        "Write valid JSON output to: sys.argv[2] (/stage/candidate/out.json)\n"
                        "Return ONLY a python3 script starting with #!/usr/bin/env python3."
                    )
                    system_msg = "You are AMI-OS Hands. Output only executable python3 code starting with #!/usr/bin/env python3 (no markdown fences)."
                else:
                    io_hint = (
                        "Input file: $1 (/stage/candidate/in.json)\n"
                        "Write valid JSON output to: $2 (/stage/candidate/out.json)\n"
                        "Return ONLY an executable script starting with #!/usr/bin/env bash (or #!/usr/bin/env python3 if no shell composition is needed)."
                    )
                    system_msg = "You are AMI-OS Hands. Output only executable script code starting with #! (no markdown fences)."

                ordered_skills = sorted(
                    verified_skills,
                    key=lambda s: (0 if (s.get("slug") and s["slug"] in task_payload.get("spec", "")) else 1),
                )
                skill_lines = [
                    f"- {s['slug']}: out={json.dumps((s['payload'].get('contract') or {}).get('output_schema', {}))}"
                    for s in ordered_skills[:25]
                    if s.get("slug")
                ]
                skills_hint = (
                    "Verified skills (/gen/bin/vgl-call <slug> <in> <out>):\n" + "\n".join(skill_lines) + "\n"
                ) if skill_lines else ""

                try:
                    provider = build_provider(provider_mode)
                    spec_txt = task_payload.get("spec", "")
                    prompt = (
                        f"Task: {task['title']}\n"
                        f"Spec: {spec_txt}\n"
                        f"Contract: {json.dumps(contract or {})}\n"
                        f"{skills_hint}"
                        f"{retry_hint}"
                        f"{io_hint}"
                    )
                    inf = provider.complete(prompt, system=system_msg)
                except (OfflineViolationError, Exception) as exc:
                    settle_budget(conn, req_id, 0.0, 0, 0, "CANCELLED")
                    with conn.cursor() as cur:
                        cur.execute(
                            "INSERT INTO vgl.tick_journal (mode, task_id, outcome, summary) VALUES ('task', %s::uuid, 'FAILED', %s) RETURNING tick_seq",
                            (task_id, f"Synthesis failed: {exc}"),
                        )
                        tick_seq = cur.fetchone()[0]
                        cur.execute("SELECT vgl.compute_homeostasis_shadow(%s::bigint, %s::real)", (tick_seq, host_p))
                    conn.commit()
                    return {"tick_seq": tick_seq, "outcome": "FAILED", "error": str(exc)}

                usd_spent = inf.cost_usd
                wh_spent = inf.energy_wh or 0.0
                settle_budget(conn, req_id, usd_spent, inf.tokens_in, inf.tokens_out, "SETTLED")
                cand_code = inf.text.strip()
                if cand_code.startswith("```"):
                    lines = cand_code.splitlines()
                    lines = lines[1:-1] if len(lines) >= 2 and lines[-1].strip() == "```" else lines[1:]
                    cand_code = "\n".join(lines).strip()
                try:
                    resolved_lang = preflight_candidate_code(cand_code, req_lang)
                except PreflightError as exc:
                    preflight_err = f"PreflightError: {exc}"

                if preflight_err is None:
                    cand_name = "candidate.py" if resolved_lang == "python3" else "candidate.sh"
                    cand_script = cand_dir / cand_name
                    cand_script.write_text(cand_code, encoding="utf-8", newline="\n")
                    os.chmod(cand_script, 0o555)
                    res = _run_in_bwrap(
                        gen_dir,
                        stage_root,
                        data_dir,
                        [f"/stage/candidate/{cand_name}", "/stage/candidate/in.json", "/stage/candidate/out.json"],
                        zone="candidate",
                        env_extra={"AMI_CALL_TRACE_FILE": "/stage/candidate/call_trace.jsonl"},
                    )

            # 6. Opaque Verifier + Contract Output Validation
            out_file = cand_dir / "out.json"
            verified = False
            verify_err = ""
            cand_err = ""
            verifier_id: str | None = None
            out_data: Any = None
            if preflight_err is not None:
                cand_err = preflight_err
                verify_err = preflight_err
            elif res.returncode == 0 and out_file.exists():
                try:
                    out_data = json.loads(out_file.read_text(encoding="utf-8"))
                    validate_contract_io(contract, task_output=out_data)
                    verifier_id, verify_code = _fetch_opaque_verifier(conn, task_id)
                    if verify_code:
                        ver_script = stage_root / "verifier" / "verify.sh"
                        ver_script.parent.mkdir(parents=True, exist_ok=True)
                        ver_script.write_text(verify_code, encoding="utf-8", newline="\n")
                        os.chmod(ver_script, 0o555)
                        vres = _run_in_bwrap(
                            gen_dir,
                            stage_root,
                            data_dir,
                            ["/stage/verifier/verify.sh"],
                            zone="verifier",
                        )
                        verified = vres.returncode == 0
                        if not verified:
                            verify_err = vres.stderr.strip() or f"Verifier exited {vres.returncode}"
                            cand_err = (
                                "Candidate ran and matched output schema, but failed task specification checks "
                                "(re-check edge cases, sorting, filtering, and vgl-call requirements in Spec)."
                            )
                    else:
                        verified = True
                except (json.JSONDecodeError, ContractValidationError) as exc:
                    cand_err = f"Output/contract error: {exc}"
                    verify_err = cand_err
            else:
                cand_err = res.stderr.strip() or (
                    f"Candidate exited {res.returncode}" if res.returncode != 0 else "Candidate did not create out.json"
                )
                verify_err = cand_err

            outcome = "VERIFIED" if verified else "FAILED"
            duration_ms = int((time.monotonic() - t0) * 1000)

            with conn.cursor() as cur:
                cur.execute("SELECT nextval('vgl.tick_journal_tick_seq_seq')")
                tick_seq = cur.fetchone()[0]
                cur.execute("SELECT set_config('vgl.current_tick_seq', %s, true)", (str(tick_seq),))

                if verified:
                    cur.execute(
                        "UPDATE vgl.nodes SET status = 'verified', payload = payload - 'last_candidate_error', last_used_at = now(), updated_at = now() WHERE id = %s::uuid",
                        (task_id,),
                    )
                    if match_status != "MATCH" and cand_code:
                        base_slug = "skill." + re.sub(r"[^a-z0-9_.-]", "_", task["slug"])
                        skill_slug = base_slug
                        rev = 1
                        while True:
                            cur.execute("SELECT 1 FROM vgl.nodes WHERE slug = %s", (skill_slug,))
                            if not cur.fetchone():
                                break
                            rev += 1
                            skill_slug = f"{base_slug}.r{rev}"
                        sk_payload = {"contract": contract, "reuse_count": 0, "source_task_id": task_id}
                        cur.execute(
                            """
                            INSERT INTO vgl.nodes (kind, slug, title, status, code, exec_lang, payload)
                            VALUES ('skill', %s, %s, 'verified', %s, %s, %s::jsonb)
                            RETURNING id
                            """,
                            (skill_slug, f"Skill for {task['slug']}", cand_code, resolved_lang, json.dumps(sk_payload)),
                        )
                        used_skill_id = str(cur.fetchone()[0])
                        if verifier_id:
                            cur.execute(
                                "INSERT INTO vgl.edges (src_id, dst_id, rel) VALUES (%s::uuid, %s::uuid, 'VERIFIED_BY') ON CONFLICT DO NOTHING",
                                (used_skill_id, verifier_id),
                            )
                        cur.execute(
                            """
                            INSERT INTO vgl.edges (src_id, dst_id, rel)
                            VALUES (%s::uuid, %s::uuid, 'SOLVED_BY')
                            ON CONFLICT (src_id, dst_id, rel) DO UPDATE SET last_used_at = now()
                            """,
                            (task_id, used_skill_id),
                        )
                        _record_calls_skill_dag(conn, used_skill_id, trace_file)
                    elif match_status == "MATCH" and used_skill_id:
                        cur.execute(
                            """
                            INSERT INTO vgl.edges (src_id, dst_id, rel)
                            VALUES (%s::uuid, %s::uuid, 'SOLVED_BY')
                            ON CONFLICT (src_id, dst_id, rel) DO UPDATE SET last_used_at = now()
                            """,
                            (task_id, used_skill_id),
                        )
                        cur.execute(
                            """
                            UPDATE vgl.nodes
                            SET payload = jsonb_set(
                                    payload,
                                    '{reuse_count}',
                                    to_jsonb(COALESCE((payload->>'reuse_count')::int, 0) + 1)
                                ),
                                last_used_at = now(),
                                updated_at = now()
                            WHERE id = %s::uuid
                            """,
                            (used_skill_id,),
                        )
                        _record_calls_skill_dag(conn, used_skill_id, trace_file)

                    if bool(task_payload.get("store_fact")) and out_data is not None:
                        cur.execute(
                            """
                            INSERT INTO vgl.nodes (kind, title, status, payload)
                            VALUES ('fact', %s, 'verified', %s::jsonb)
                            RETURNING id
                            """,
                            (
                                f"Verified output for {task['slug']}",
                                json.dumps({"output": out_data, "tick_seq": tick_seq, "task_id": task_id}),
                            ),
                        )
                        fact_id = str(cur.fetchone()[0])
                        if used_skill_id:
                            cur.execute(
                                "INSERT INTO vgl.edges (src_id, dst_id, rel) VALUES (%s::uuid, %s::uuid, 'PRODUCED') ON CONFLICT DO NOTHING",
                                (used_skill_id, fact_id),
                            )
                else:
                    new_fails = int(task_payload.get("fail_count") or 0) + 1
                    new_status = "blocked" if new_fails >= 3 else "failed"
                    cur.execute(
                        """
                        UPDATE vgl.nodes
                        SET status = %s,
                            payload = payload || jsonb_build_object('fail_count', %s::int, 'last_candidate_error', %s::text),
                            updated_at = now()
                        WHERE id = %s::uuid
                        """,
                        (new_status, new_fails, cand_err[:600], task_id),
                    )

                cur.execute(
                    """
                    INSERT INTO vgl.tick_journal (tick_seq, mode, task_id, skill_id, outcome, summary, duration_ms, usd_spent, wh_spent)
                    VALUES (%s, 'task', %s::uuid, %s::uuid, %s, %s, %s, %s, %s)
                    """,
                    (
                        tick_seq,
                        task_id,
                        used_skill_id,
                        outcome,
                        "OK" if verified else verify_err[:500],
                        duration_ms,
                        usd_spent,
                        wh_spent,
                    ),
                )
                cur.execute("SELECT vgl.compute_homeostasis_shadow(%s::bigint, %s::real)", (tick_seq, host_p))

            if verified and match_status != "MATCH":
                new_hash, _ = ensure_materialized(s_dir, _fetch_verified_skills(conn))
                with conn.cursor() as cur:
                    cur.execute(
                        "UPDATE vgl.kernel_state SET active_generation_hash = %s, last_tick_at = now() WHERE id = 1",
                        (new_hash,),
                    )

            conn.commit()
            return {"tick_seq": tick_seq, "outcome": outcome, "fastpath": match_status == "MATCH"}
    finally:
        shutil.rmtree(stage_root, ignore_errors=True)
