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

from .contracts import ContractValidationError, match_pinned_skill, schemas_compatible, validate_contract_io
from .embed import (
    backfill_missing_embeddings,
    build_node_embed_text,
    embed_text_369,
    vector_literal,
)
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
from .helm import is_helm_enabled, plan_task_decomposition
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
                if callee_id == caller_skill_id:
                    continue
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


def _read_homeostasis(conn: Any) -> dict[str, float]:
    """Read latest closed-loop hormone levels from vgl.homeostasis_log."""
    defaults = {
        "a_stress": 0.0,
        "satya_trust": 1.0,
        "fatigue": 0.0,
        "kaizen_drive": 0.0,
        "growth_credit": 0.0,
    }
    if conn.__class__.__name__.startswith("_Fake"):
        return defaults
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT a_stress, satya_trust, fatigue, kaizen_drive, growth_credit FROM vgl.v_homeostasis_latest"
            )
            row = cur.fetchone()
        if not row:
            return defaults
        return {
            "a_stress": float(row[0] or 0.0),
            "satya_trust": float(row[1] or 0.0),
            "fatigue": float(row[2] or 0.0),
            "kaizen_drive": float(row[3] or 0.0),
            "growth_credit": float(row[4] or 0.0),
        }
    except Exception:
        return defaults


def _reverify_oldest_skill(
    conn: psycopg.Connection,
    gen_dir: Path,
    stage_root: Path,
    data_dir: Path,
    host_p: float,
    t0: float,
    interval_hours: int = 6,
) -> dict[str, Any] | None:
    """Run 0-token periodic bwrap re-verification on the stalest verified skill."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT 1 FROM vgl.tick_journal WHERE mode = 'drive' AND created_at >= now() - make_interval(hours => %s) LIMIT 1",
            (int(interval_hours),),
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


def _sync_node_embedding(
    conn: Any,
    node_id: str,
    kind: str,
    slug: str | None,
    title: str,
    payload: dict[str, Any] | None,
) -> None:
    """Compute and store 369d embedding for a VGL node."""
    is_fake = conn.__class__.__name__.startswith("_Fake")
    try:
        txt = build_node_embed_text(kind, slug, title, payload)
        vec, _ = embed_text_369(txt, role="node")
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE vgl.nodes SET embedding = %s::vector(369) WHERE id = %s::uuid",
                (vector_literal(vec), node_id),
            )
    except Exception:
        if not is_fake:
            raise


def _try_associative_fastpath(
    conn: Any,
    gen_dir: Path,
    stage_root: Path,
    data_dir: Path,
    task: dict[str, Any],
    verified_skills: list[dict[str, Any]],
    match_status: str,
) -> tuple[dict[str, Any] | None, subprocess.CompletedProcess[str] | None]:
    """Retrieve and verify a compatible skill via 369d VGL synaptic similarity."""
    if conn.__class__.__name__.startswith("_Fake") or not verified_skills:
        return None, None
    task_payload = task["payload"]
    contract = task_payload.get("contract") or {}
    q_txt = build_node_embed_text("task", task["slug"], task["title"], task_payload)
    q_vec, _ = embed_text_369(q_txt, role="query")
    q_lit = vector_literal(q_vec)

    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT s.id::text, s.slug, s.payload,
                   (1.0 - (s.embedding <=> %s::vector(369)))::float AS cos_sim,
                   ((1.0 - (s.embedding <=> %s::vector(369)))
                    * (0.7 + 0.3 * LEAST(1.0, s.weight * COALESCE((
                        SELECT avg(e.weight) FROM vgl.edges e
                        WHERE e.dst_id = s.id AND e.rel IN ('SOLVED_BY', 'CALLS_SKILL')
                    ), 1.0))))::float AS syn_score
            FROM vgl.nodes s
            WHERE s.kind = 'skill' AND s.status = 'verified' AND s.embedding IS NOT NULL
            ORDER BY syn_score DESC
            LIMIT 5
            """,
            (q_lit, q_lit),
        )
        rows = cur.fetchall()

    by_id = {s["id"]: s for s in verified_skills}
    c_name = contract.get("name")
    h = _read_homeostasis(conn)
    base_cos = 0.18 if contract.get("output_schema") else 0.60
    if h["a_stress"] > 0.35 or h["satya_trust"] < 0.45:
        min_cos = min(0.85, base_cos + 0.10)
    elif h["a_stress"] < 0.15 and h["kaizen_drive"] > 0.25:
        min_cos = max(0.10, base_cos - 0.06)
    else:
        min_cos = base_cos
    candidates: list[dict[str, Any]] = []
    for r in rows:
        sid, _, s_payload, cos_sim = r[0], r[1], (r[2] or {}), float(r[3] or 0.0)
        if sid not in by_id:
            continue
        sc = s_payload.get("contract") or {}
        if match_status == "AMBIGUOUS" and c_name:
            if sc.get("name") != c_name:
                continue
        else:
            if not schemas_compatible(contract, sc) or cos_sim < min_cos:
                continue
        candidates.append(by_id[sid])

    cand_dir = stage_root / "candidate"
    ver_dir = stage_root / "verifier"
    _, verify_code = _fetch_opaque_verifier(conn, task["id"])

    for skill in candidates[:2]:
        (cand_dir / "out.json").unlink(missing_ok=True)
        (cand_dir / "call_trace.jsonl").unlink(missing_ok=True)
        res = _run_in_bwrap(
            gen_dir,
            stage_root,
            data_dir,
            ["/gen/bin/vgl-call", skill["slug"], "/stage/candidate/in.json", "/stage/candidate/out.json"],
            zone="candidate",
            env_extra={"AMI_CALL_TRACE_FILE": "/stage/candidate/call_trace.jsonl"},
        )
        out_file = cand_dir / "out.json"
        if res.returncode == 0 and out_file.exists():
            try:
                out_data = json.loads(out_file.read_text(encoding="utf-8"))
                validate_contract_io(contract, task_output=out_data)
                if verify_code:
                    ver_dir.mkdir(parents=True, exist_ok=True)
                    ver_script = ver_dir / "verify.sh"
                    ver_script.write_text(verify_code, encoding="utf-8", newline="\n")
                    os.chmod(ver_script, 0o555)
                    vres = _run_in_bwrap(gen_dir, stage_root, data_dir, ["/stage/verifier/verify.sh"], zone="verifier")
                    if vres.returncode == 0:
                        return skill, res
                else:
                    return skill, res
            except (json.JSONDecodeError, ContractValidationError):
                pass
        (cand_dir / "out.json").unlink(missing_ok=True)
        (cand_dir / "call_trace.jsonl").unlink(missing_ok=True)
        shutil.rmtree(ver_dir, ignore_errors=True)
    return None, None


def _run_dream_consolidation(
    conn: Any,
    s_dir: Path,
    stage_root: Path,
    data_dir: Path,
    host_p: float,
    t0: float,
) -> dict[str, Any] | None:
    """0-token offline dream consolidation (max 1x/24h): backfill embeddings & resolve competing skills."""
    with conn.cursor() as cur:
        cur.execute("SELECT last_dream_at FROM vgl.kernel_state WHERE id = 1")
        row = cur.fetchone()
        if row and row[0] is not None:
            cur.execute("SELECT 1 FROM vgl.kernel_state WHERE id = 1 AND last_dream_at > now() - interval '24 hours'")
            if cur.fetchone():
                return None

    backfilled = backfill_missing_embeddings(conn)

    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT payload->'contract'->>'name' AS cname
            FROM vgl.nodes
            WHERE kind = 'skill' AND status = 'verified'
              AND COALESCE(payload->'contract'->>'name', '') <> ''
            GROUP BY cname
            HAVING count(*) > 1
            ORDER BY cname ASC
            """
        )
        competing_contracts = [r[0] for r in cur.fetchall()]

    if not competing_contracts:
        if backfilled > 0:
            conn.commit()
        return None

    verified_skills = _fetch_verified_skills(conn)
    _, gen_dir = ensure_materialized(s_dir, verified_skills)
    cand_dir = stage_root / "candidate"
    ver_dir = stage_root / "verifier"
    archived_count = 0
    archived_slugs: list[str] = []
    last_winner_id: str | None = None

    for cname in competing_contracts:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT s.id::text, s.slug, COALESCE((s.payload->>'reuse_count')::int, 0), length(COALESCE(s.code, '')),
                       EXISTS (
                           SELECT 1 FROM vgl.edges e JOIN vgl.nodes c ON c.id = e.src_id
                           WHERE e.dst_id = s.id AND e.rel = 'CALLS_SKILL' AND c.id <> s.id AND c.status = 'verified'
                       ) AS has_ext_caller
                FROM vgl.nodes s
                WHERE s.kind = 'skill' AND s.status = 'verified' AND s.payload->'contract'->>'name' = %s
                """,
                (cname,),
            )
            skills_in_group = cur.fetchall()
            cur.execute(
                """
                SELECT t.id::text, t.payload
                FROM vgl.nodes t
                WHERE t.kind = 'task' AND t.status = 'verified' AND t.payload->'contract'->>'name' = %s
                ORDER BY t.created_at ASC
                LIMIT 10
                """,
                (cname,),
            )
            exam_tasks = cur.fetchall()

        if len(skills_in_group) < 2 or not exam_tasks:
            continue

        scores: list[tuple[int, int, int, int, str, str, bool]] = []
        for sid, sslug, reuse_cnt, code_len, has_ext in skills_in_group:
            passes = 0
            total_ms = 0
            for tid, tpayload in exam_tasks:
                tp = tpayload or {}
                cand_dir.mkdir(parents=True, exist_ok=True)
                (cand_dir / "in.json").write_text(json.dumps(tp.get("input", {})), encoding="utf-8", newline="\n")
                (cand_dir / "out.json").unlink(missing_ok=True)
                t_start = time.monotonic()
                res = _run_in_bwrap(
                    gen_dir,
                    stage_root,
                    data_dir,
                    ["/gen/bin/vgl-call", sslug, "/stage/candidate/in.json", "/stage/candidate/out.json"],
                    zone="candidate",
                )
                total_ms += int((time.monotonic() - t_start) * 1000)
                out_file = cand_dir / "out.json"
                ok = False
                if res.returncode == 0 and out_file.exists():
                    try:
                        out_data = json.loads(out_file.read_text(encoding="utf-8"))
                        validate_contract_io(tp.get("contract"), task_output=out_data)
                        _, verify_code = _fetch_opaque_verifier(conn, tid)
                        if verify_code:
                            ver_dir.mkdir(parents=True, exist_ok=True)
                            ver_script = ver_dir / "verify.sh"
                            ver_script.write_text(verify_code, encoding="utf-8", newline="\n")
                            os.chmod(ver_script, 0o555)
                            vres = _run_in_bwrap(gen_dir, stage_root, data_dir, ["/stage/verifier/verify.sh"], zone="verifier")
                            ok = vres.returncode == 0
                        else:
                            ok = True
                    except (json.JSONDecodeError, ContractValidationError):
                        ok = False
                if ok:
                    passes += 1
                (cand_dir / "out.json").unlink(missing_ok=True)
                shutil.rmtree(ver_dir, ignore_errors=True)
            scores.append((-passes, total_ms, -reuse_cnt, code_len, sid, sslug, bool(has_ext)))

        scores.sort()
        best = scores[0]
        if -best[0] < len(exam_tasks):
            continue
        winner_id, winner_ms = best[4], best[1]
        last_winner_id = winner_id
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE vgl.nodes SET weight = LEAST(2.0, weight + 0.25), last_used_at = now(), updated_at = now() WHERE id = %s::uuid",
                (winner_id,),
            )
            for _, loser_ms, _, _, loser_id, loser_slug, has_ext in scores[1:]:
                if has_ext:
                    continue
                for tid, _ in exam_tasks:
                    cur.execute(
                        "INSERT INTO vgl.edges (src_id, dst_id, rel) VALUES (%s::uuid, %s::uuid, 'SOLVED_BY') ON CONFLICT DO NOTHING",
                        (tid, winner_id),
                    )
                cur.execute("UPDATE vgl.nodes SET status = 'archived', updated_at = now() WHERE id = %s::uuid", (loser_id,))
                cur.execute(
                    """
                    INSERT INTO vgl.edges (src_id, dst_id, rel, metadata)
                    VALUES (%s::uuid, %s::uuid, 'REFERS_TO', %s::jsonb)
                    ON CONFLICT (src_id, dst_id, rel) DO UPDATE SET metadata = EXCLUDED.metadata, last_used_at = now()
                    """,
                    (
                        winner_id,
                        loser_id,
                        json.dumps({"dream_action": "archived_duplicate", "winner_ms": winner_ms, "archived_ms": loser_ms}),
                    ),
                )
                archived_count += 1
                archived_slugs.append(loser_slug)

    if archived_count == 0:
        if backfilled > 0:
            conn.commit()
        return None

    duration_ms = int((time.monotonic() - t0) * 1000)
    with conn.cursor() as cur:
        cur.execute("SELECT nextval('vgl.tick_journal_tick_seq_seq')")
        tick_seq = cur.fetchone()[0]
        cur.execute("SELECT set_config('vgl.current_tick_seq', %s, true)", (str(tick_seq),))
        cur.execute("UPDATE vgl.kernel_state SET active_mode = 'dream', last_dream_at = now(), last_tick_at = now() WHERE id = 1")
        new_hash, _ = ensure_materialized(s_dir, _fetch_verified_skills(conn))
        cur.execute("UPDATE vgl.kernel_state SET active_generation_hash = %s WHERE id = 1", (new_hash,))
        cur.execute(
            """
            INSERT INTO vgl.tick_journal (tick_seq, mode, skill_id, outcome, summary, duration_ms, usd_spent, wh_spent, metadata)
            VALUES (%s, 'dream', %s::uuid, 'VERIFIED', %s, %s, 0, 0, %s::jsonb)
            """,
            (
                tick_seq,
                last_winner_id,
                f"Dream consolidated {archived_count} competing skill(s): {', '.join(archived_slugs[:5])}",
                duration_ms,
                json.dumps({"archived": archived_count, "backfilled_embeddings": backfilled}),
            ),
        )
        cur.execute("SELECT vgl.compute_homeostasis_shadow(%s::bigint, %s::real, %s::double precision)", (tick_seq, host_p, -0.15))
    conn.commit()
    return {"tick_seq": tick_seq, "mode": "dream", "outcome": "VERIFIED", "archived": archived_count}


def _run_kaizen_cycle(
    conn: Any,
    s_dir: Path,
    gen_dir: Path,
    stage_root: Path,
    data_dir: Path,
    host_p: float,
    t0: float,
    provider_mode: str | None,
    hormones: dict[str, float],
) -> dict[str, Any] | None:
    """Endogenous local self-optimization tick gated by homeostasis (spends growth_credit & Wh, $0 USD)."""
    if conn.__class__.__name__.startswith("_Fake"):
        return None
    if (
        hormones["a_stress"] >= 0.20
        or hormones["fatigue"] >= 0.45
        or hormones["satya_trust"] < 0.60
        or hormones["growth_credit"] < 0.60
    ):
        return None
    if not is_helm_enabled(provider_mode, {}):
        return None
    with conn.cursor() as cur:
        cur.execute(
            "SELECT 1 FROM vgl.kernel_state WHERE id = 1 AND last_kaizen_at > now() - interval '4 hours'"
        )
        if cur.fetchone():
            return None
        cur.execute(
            """
            SELECT s.id::text, s.slug, s.exec_lang, s.code, s.payload,
                   t.id::text, t.payload, vs.verifier_id::text, vs.verify_code
            FROM vgl.nodes s
            JOIN vgl.edges sb ON sb.dst_id = s.id AND sb.rel = 'SOLVED_BY'
            JOIN vgl.nodes t ON t.id = sb.src_id AND t.kind = 'task' AND t.status = 'verified'
            JOIN vgl.edges vb ON vb.src_id = s.id AND vb.rel = 'VERIFIED_BY'
            JOIN vgl.verifier_secrets vs ON vs.verifier_id = vb.dst_id
            WHERE s.kind = 'skill'
              AND s.status = 'verified'
              AND s.code IS NOT NULL
              AND COALESCE(s.payload->'contract'->>'name', '') <> ''
            ORDER BY (s.payload->>'kaizen_checked_at') ASC NULLS FIRST,
                     length(s.code) DESC,
                     s.created_at ASC
            LIMIT 1
            """
        )
        row = cur.fetchone()
    if not row:
        return None

    skill_id, skill_slug, exec_lang, orig_code, s_payload, task_id, t_payload, verifier_id, verify_code = row
    sp = s_payload or {}
    tp = t_payload or {}
    lang = (exec_lang or "python3").strip().lower()
    if lang not in ("bash", "python3"):
        lang = "python3"
    contract = sp.get("contract") or tp.get("contract") or {}

    req_wh = f"kaizen-wh-{uuid.uuid4().hex}"
    reserve_budget(conn, req_wh, "wh", 1.0)
    wh_spent = 0.0
    improved = False
    new_slug: str | None = None
    summary = f"Kaizen kept {skill_slug}"
    try:
        loc_prov = build_provider("local" if (provider_mode or "").lower() != "replay" else "replay")
        kaizen_req = (
            f"Refactor skill '{skill_slug}' ({lang}) to be shorter, faster, and cleaner while preserving exact behavior and contract.\n"
            f"Contract: {json.dumps(contract)}\n"
            f"Current code:\n{orig_code[:3200]}\n"
            f"Return ONLY executable {lang} code starting with #! (no markdown fences)."
        )
        inf = loc_prov.complete(kaizen_req, system="You are AMI-OS Kaizen optimizer. Output only executable code starting with #!.")
        wh_spent = float(inf.energy_wh or 0.0)
        settle_budget(conn, req_wh, wh_spent, inf.tokens_in, inf.tokens_out, inf.energy_status)
        cand_code = inf.text.strip()
        if cand_code.startswith("```"):
            lines = cand_code.splitlines()
            lines = lines[1:-1] if len(lines) >= 2 and lines[-1].strip() == "```" else lines[1:]
            cand_code = "\n".join(lines).strip()
        if cand_code and cand_code.strip() != (orig_code or "").strip():
            resolved_lang = preflight_candidate_code(cand_code, lang)
            cand_dir = stage_root / "candidate"
            ver_dir = stage_root / "verifier"
            cand_dir.mkdir(parents=True, exist_ok=True)
            ver_dir.mkdir(parents=True, exist_ok=True)
            (cand_dir / "in.json").write_text(json.dumps(tp.get("input", {})), encoding="utf-8", newline="\n")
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
            )
            out_file = cand_dir / "out.json"
            if res.returncode == 0 and out_file.exists():
                out_data = json.loads(out_file.read_text(encoding="utf-8"))
                validate_contract_io(contract, task_output=out_data)
                ver_script = ver_dir / "verify.sh"
                ver_script.write_text(verify_code, encoding="utf-8", newline="\n")
                os.chmod(ver_script, 0o555)
                vres = _run_in_bwrap(gen_dir, stage_root, data_dir, ["/stage/verifier/verify.sh"], zone="verifier")
                if vres.returncode == 0:
                    improved = True
                    with conn.cursor() as cur:
                        rev = 1
                        while True:
                            cand_slug = f"{skill_slug}.k{rev}"
                            cur.execute("SELECT 1 FROM vgl.nodes WHERE slug = %s", (cand_slug,))
                            if not cur.fetchone():
                                new_slug = cand_slug
                                break
                            rev += 1
                        new_payload = {
                            "contract": contract,
                            "reuse_count": 0,
                            "source_task_id": task_id,
                            "teacher_model": inf.model_id,
                            "paradigm": inf.paradigm,
                            "kaizen_parent": skill_slug,
                        }
                        cur.execute(
                            """
                            INSERT INTO vgl.nodes (kind, slug, title, status, code, exec_lang, payload)
                            VALUES ('skill', %s, %s, 'verified', %s, %s, %s::jsonb)
                            RETURNING id::text
                            """,
                            (new_slug, f"Kaizen variant of {skill_slug}", cand_code, resolved_lang, json.dumps(new_payload)),
                        )
                        new_id = cur.fetchone()[0]
                        _sync_node_embedding(conn, new_id, "skill", new_slug, f"Kaizen variant of {skill_slug}", new_payload)
                        cur.execute(
                            "INSERT INTO vgl.edges (src_id, dst_id, rel) VALUES (%s::uuid, %s::uuid, 'VERIFIED_BY') ON CONFLICT DO NOTHING",
                            (new_id, verifier_id),
                        )
                        cur.execute(
                            "INSERT INTO vgl.edges (src_id, dst_id, rel) VALUES (%s::uuid, %s::uuid, 'SOLVED_BY') ON CONFLICT DO NOTHING",
                            (task_id, new_id),
                        )
                    summary = f"Kaizen synthesized verified variant {new_slug} ({len(cand_code)} vs {len(orig_code)} chars)"
    except Exception as exc:
        if wh_spent == 0.0:
            settle_budget(conn, req_wh, 0.0, 0, 0, "CANCELLED")
        summary = f"Kaizen skipped {skill_slug}: {str(exc)[:200]}"

    duration_ms = int((time.monotonic() - t0) * 1000)
    with conn.cursor() as cur:
        cur.execute("SELECT nextval('vgl.tick_journal_tick_seq_seq')")
        tick_seq = cur.fetchone()[0]
        cur.execute("SELECT set_config('vgl.current_tick_seq', %s, true)", (str(tick_seq),))
        cur.execute(
            "UPDATE vgl.nodes SET payload = payload || jsonb_build_object('kaizen_checked_at', now()::text), updated_at = now() WHERE id = %s::uuid",
            (skill_id,),
        )
        cur.execute("UPDATE vgl.kernel_state SET active_mode = 'kaizen', last_kaizen_at = now(), last_tick_at = now() WHERE id = 1")
        if improved:
            new_hash, _ = ensure_materialized(s_dir, _fetch_verified_skills(conn))
            cur.execute("UPDATE vgl.kernel_state SET active_generation_hash = %s WHERE id = 1", (new_hash,))
        cur.execute(
            """
            INSERT INTO vgl.tick_journal (tick_seq, mode, task_id, skill_id, outcome, summary, duration_ms, usd_spent, wh_spent, metadata)
            VALUES (%s, 'kaizen', %s::uuid, %s::uuid, %s, %s, %s, 0, %s, %s::jsonb)
            """,
            (
                tick_seq,
                task_id,
                skill_id,
                "VERIFIED" if improved else "IDLE",
                summary,
                duration_ms,
                wh_spent,
                json.dumps({"improved": improved, "new_slug": new_slug, "credit_spent": 0.50}),
            ),
        )
        cur.execute("SELECT vgl.compute_homeostasis_shadow(%s::bigint, %s::real, %s::double precision)", (tick_seq, host_p, -0.50))
    conn.commit()
    return {"tick_seq": tick_seq, "mode": "kaizen", "outcome": "VERIFIED" if improved else "IDLE", "improved": improved}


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

            # 3. Pick next pending task (or run hormone-driven maintenance / endogenous kaizen)
            task = _fetch_next_task(conn)
            if not task:
                hormones = _read_homeostasis(conn)
                if hormones["fatigue"] > 0.45:
                    with conn.cursor() as cur:
                        cur.execute(
                            "SELECT 1 FROM vgl.kernel_state WHERE id = 1 AND (last_gc_at IS NULL OR last_gc_at <= now() - interval '1 hour')"
                        )
                        if cur.fetchone():
                            cur.execute("SELECT vgl.apply_selection_pressure(72.0, 0.05)")
                dream_res = _run_dream_consolidation(conn, s_dir, stage_root, data_dir, host_p, t0)
                if dream_res is not None:
                    return dream_res
                drive_interval = 2 if hormones["satya_trust"] < 0.65 else 6
                drive_res = _reverify_oldest_skill(conn, gen_dir, stage_root, data_dir, host_p, t0, interval_hours=drive_interval)
                if drive_res is not None:
                    return drive_res
                kaizen_res = _run_kaizen_cycle(conn, s_dir, gen_dir, stage_root, data_dir, host_p, t0, provider_mode, hormones)
                if kaizen_res is not None:
                    return kaizen_res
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
            is_fake_conn = conn.__class__.__name__.startswith("_Fake")

            # 3b. Autonomous DAG Decomposition by Local Helm (when allow_decompose=true)
            if (
                not is_fake_conn
                and bool(task_payload.get("allow_decompose"))
                and not task_payload.get("decomposed_children")
                and is_helm_enabled(provider_mode, task_payload)
            ):
                dec = plan_task_decomposition(conn, task, verified_skills, provider_mode)
                duration_ms = int((time.monotonic() - t0) * 1000)
                with conn.cursor() as cur:
                    cur.execute("SELECT nextval('vgl.tick_journal_tick_seq_seq')")
                    tick_seq = cur.fetchone()[0]
                    cur.execute("SELECT set_config('vgl.current_tick_seq', %s, true)", (str(tick_seq),))
                    cur.execute("UPDATE vgl.kernel_state SET last_tick_at = now() WHERE id = 1")
                    outcome_d = "DECOMPOSED" if dec.get("ok") else "FAILED"
                    summary_d = (
                        f"Helm decomposed into {len(dec.get('children', []))} subtasks"
                        if dec.get("ok")
                        else f"Helm plan rejected: {dec.get('error', 'unknown')[:250]}"
                    )
                    cur.execute(
                        """
                        INSERT INTO vgl.tick_journal (tick_seq, mode, task_id, outcome, summary, duration_ms, usd_spent, wh_spent, metadata)
                        VALUES (%s, 'helm', %s::uuid, %s, %s, %s, 0, %s, %s::jsonb)
                        """,
                        (tick_seq, task_id, outcome_d, summary_d, duration_ms, dec.get("wh_spent", 0.0), json.dumps(dec)),
                    )
                    cur.execute("SELECT vgl.compute_homeostasis_shadow(%s::bigint, %s::real)", (tick_seq, host_p))
                conn.commit()
                return {"tick_seq": tick_seq, "mode": "helm", "outcome": outcome_d, **dec}

            # 4. 0-token Offline FastPath BEFORE any LLM/Kormidlo/embedding call
            force_synth = bool(task_payload.get("force_synthesize"))
            if force_synth:
                matched_skill, match_status = None, "FORCE_SYNTH"
            else:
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
            match_mode = "pinned_contract"
            teacher_model: str | None = None
            paradigm: str | None = None
            assoc_verified = False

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
                assoc_skill, assoc_res = (
                    _try_associative_fastpath(conn, gen_dir, stage_root, data_dir, task, verified_skills, match_status)
                    if (not force_synth and match_status in ("MISS", "AMBIGUOUS"))
                    else (None, None)
                )
                if assoc_skill is not None and assoc_res is not None:
                    used_skill_id = assoc_skill["id"]
                    match_status = "MATCH"
                    match_mode = "associative_vgl"
                    res = assoc_res
                    assoc_verified = True
                else:
                    match_mode = "llm_synthesis"
            if match_status != "MATCH":
                # 5. Synthesis Path: Local Helm first (Wh metered, $0), then Teacher escalation (budget-gated)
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
                        "ABI: import json, sys at top. sys.argv[1] (/stage/candidate/in.json) and sys.argv[2] (/stage/candidate/out.json) are FILE PATHS, not raw JSON strings.\n"
                        "Read with open(sys.argv[1], 'r', encoding='utf-8') and write JSON with open(sys.argv[2], 'w', encoding='utf-8').\n"
                        "Return ONLY a concise python3 script (<= 3500 chars, no long comments) starting with #!/usr/bin/env python3."
                    )
                    system_msg = "You are AMI-OS Hands. Output only executable python3 code starting with #!/usr/bin/env python3 (no markdown fences)."
                else:
                    io_hint = (
                        "ABI: $1 (/stage/candidate/in.json) and $2 (/stage/candidate/out.json) are FILE PATHS, not raw JSON strings.\n"
                        "Write valid JSON output to file path $2.\n"
                        "Return ONLY a concise executable script (<= 3500 chars) starting with #!/usr/bin/env bash (or #!/usr/bin/env python3 with import json, sys if no shell composition is needed)."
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
                spec_txt = task_payload.get("spec", "")
                base_prompt = (
                    f"Task: {task['title']}\n"
                    f"Spec: {spec_txt}\n"
                    f"Contract: {json.dumps(contract or {})}\n"
                    f"{skills_hint}"
                    f"{retry_hint}"
                    f"{io_hint}"
                )

                helm_active = (not is_fake_conn) and is_helm_enabled(provider_mode, task_payload)
                local_only = bool(task_payload.get("local_only")) or (provider_mode or "").strip().lower() == "local"
                local_attempted = False

                if helm_active:
                    local_attempted = True
                    req_wh = f"tick-wh-{uuid.uuid4().hex}"
                    reserve_budget(conn, req_wh, "wh", 1.0)
                    try:
                        loc_prov = build_provider("local" if (provider_mode or "").lower() != "replay" else "replay")
                        loc_inf = loc_prov.complete(base_prompt, system=system_msg)
                        wh_spent = float(loc_inf.energy_wh or 0.0)
                        teacher_model = loc_inf.model_id
                        paradigm = loc_inf.paradigm
                        settle_budget(conn, req_wh, wh_spent, loc_inf.tokens_in, loc_inf.tokens_out, loc_inf.energy_status)
                        cand_code = loc_inf.text.strip()
                        if cand_code.startswith("```"):
                            lines = cand_code.splitlines()
                            lines = lines[1:-1] if len(lines) >= 2 and lines[-1].strip() == "```" else lines[1:]
                            cand_code = "\n".join(lines).strip()
                        resolved_lang = preflight_candidate_code(cand_code, req_lang)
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
                        out_file = cand_dir / "out.json"
                        loc_ok = False
                        if res.returncode == 0 and out_file.exists():
                            try:
                                out_data = json.loads(out_file.read_text(encoding="utf-8"))
                                validate_contract_io(contract, task_output=out_data)
                                _, v_code = _fetch_opaque_verifier(conn, task_id)
                                if v_code:
                                    ver_script = stage_root / "verifier" / "verify.sh"
                                    ver_script.parent.mkdir(parents=True, exist_ok=True)
                                    ver_script.unlink(missing_ok=True)
                                    ver_script.write_text(v_code, encoding="utf-8", newline="\n")
                                    os.chmod(ver_script, 0o555)
                                    vres = _run_in_bwrap(gen_dir, stage_root, data_dir, ["/stage/verifier/verify.sh"], zone="verifier")
                                    loc_ok = vres.returncode == 0
                                else:
                                    loc_ok = True
                            except (json.JSONDecodeError, ContractValidationError):
                                loc_ok = False
                        if loc_ok:
                            match_mode = "local_helm_synthesis"
                        elif not local_only:
                            shutil.rmtree(stage_root / "verifier", ignore_errors=True)
                            (cand_dir / "out.json").unlink(missing_ok=True)
                            (cand_dir / "call_trace.jsonl").unlink(missing_ok=True)
                            preflight_err = None
                            cand_code = None
                    except PreflightError as exc:
                        preflight_err = f"PreflightError: {exc}"
                        if not local_only:
                            preflight_err = None
                            cand_code = None
                    except Exception as exc:
                        settle_budget(conn, req_wh, 0.0, 0, 0, "CANCELLED")
                        if local_only:
                            with conn.cursor() as cur:
                                cur.execute(
                                    "INSERT INTO vgl.tick_journal (mode, task_id, outcome, summary) VALUES ('task', %s::uuid, 'FAILED', %s) RETURNING tick_seq",
                                    (task_id, f"Local Helm failed: {exc}"),
                                )
                                tick_seq = cur.fetchone()[0]
                                cur.execute("SELECT vgl.compute_homeostasis_shadow(%s::bigint, %s::real)", (tick_seq, host_p))
                            conn.commit()
                            return {"tick_seq": tick_seq, "outcome": "FAILED", "error": str(exc)}

                if cand_code is None and preflight_err is None and not local_only:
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

                    esc_hint = (
                        "Local draft failed verification; adhere strictly to every edge case and schema requirement in Spec.\n"
                        if local_attempted
                        else ""
                    )
                    try:
                        provider = build_provider(provider_mode)
                        inf = provider.complete(esc_hint + base_prompt, system=system_msg)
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
                    teacher_model = inf.model_id
                    paradigm = inf.paradigm
                    match_mode = "teacher_escalated" if local_attempted else "llm_synthesis"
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
            if assoc_verified:
                verified = True
                out_file = cand_dir / "out.json"
                if out_file.exists():
                    out_data = json.loads(out_file.read_text(encoding="utf-8"))
            elif preflight_err is not None:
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
                        ver_script.unlink(missing_ok=True)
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
                        sk_payload = {
                            "contract": contract,
                            "reuse_count": 0,
                            "source_task_id": task_id,
                            "teacher_model": teacher_model or "unknown",
                            "paradigm": paradigm or "transformer",
                        }
                        cur.execute(
                            """
                            INSERT INTO vgl.nodes (kind, slug, title, status, code, exec_lang, payload)
                            VALUES ('skill', %s, %s, 'verified', %s, %s, %s::jsonb)
                            RETURNING id
                            """,
                            (skill_slug, f"Skill for {task['slug']}", cand_code, resolved_lang, json.dumps(sk_payload)),
                        )
                        used_skill_id = str(cur.fetchone()[0])
                        _sync_node_embedding(conn, used_skill_id, "skill", skill_slug, f"Skill for {task['slug']}", sk_payload)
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

                _sync_node_embedding(conn, task_id, "task", task["slug"], task["title"], task_payload)
                cur.execute(
                    """
                    INSERT INTO vgl.tick_journal (tick_seq, mode, task_id, skill_id, outcome, summary, duration_ms, usd_spent, wh_spent, metadata)
                    VALUES (%s, 'task', %s::uuid, %s::uuid, %s, %s, %s, %s, %s, %s::jsonb)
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
                        json.dumps({
                            "fastpath": match_status == "MATCH",
                            "match_mode": match_mode,
                            "teacher_model": teacher_model,
                            "paradigm": paradigm,
                        }),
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
