"""AMI-OS Local Helm (Kormidlo): DAG decomposition, plan validation, and local-first routing."""

from __future__ import annotations

import json
import os
import re
import urllib.request
import uuid
from typing import Any

from .gates import reserve_budget, settle_budget
from .providers import build_provider

_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,47}$")
_INJECT_MARKERS = ("vgl.verifier_secrets", "status = 'verified'", "ignore all previous", "rm -rf")


class HelmPlanError(ValueError):
    """Raised when a Helm decomposition plan fails structural or safety validation."""


def is_helm_enabled(provider_mode: str | None = None, task_payload: dict[str, Any] | None = None) -> bool:
    """Return True when Local Helm should participate for this tick."""
    tp = task_payload or {}
    if tp.get("teacher_only"):
        return False
    if tp.get("local_only") or tp.get("allow_decompose") or tp.get("use_helm"):
        return True
    pm = (provider_mode or os.environ.get("AMI_PROVIDER_MODE", "openrouter")).strip().lower()
    if pm == "local":
        return True
    if pm in ("offline", "replay"):
        return False
    hm = os.environ.get("AMI_HELM_MODE", "auto").strip().lower()
    if hm == "off":
        return False
    if hm == "local":
        return True
    url = os.environ.get("AMI_LOCAL_LLM_URL", "http://127.0.0.1:8080/v1/chat/completions")
    health_url = url.rsplit("/v1/", 1)[0] + "/health"
    try:
        with urllib.request.urlopen(health_url, timeout=1.5) as resp:
            return resp.status == 200
    except Exception:
        return False


def validate_helm_plan(plan: Any) -> dict[str, Any]:
    """Validate Helm JSON plan for DAG acyclicity, bounds, and injection safety."""
    if not isinstance(plan, dict):
        raise HelmPlanError("Helm plan must be a JSON object")
    if plan.get("action") != "decompose":
        raise HelmPlanError(f"Unsupported Helm action: {plan.get('action')}")
    subtasks = plan.get("subtasks")
    if not isinstance(subtasks, list) or not (1 <= len(subtasks) <= 4):
        raise HelmPlanError("subtasks must be a list of 1..4 items")

    seen_suffixes: set[str] = set()
    for idx, st in enumerate(subtasks):
        if not isinstance(st, dict):
            raise HelmPlanError(f"subtask[{idx}] must be an object")
        suffix = str(st.get("slug_suffix", "")).strip()
        if not _SLUG_RE.match(suffix) or suffix in seen_suffixes:
            raise HelmPlanError(f"Invalid or duplicate slug_suffix: {suffix!r}")
        seen_suffixes.add(suffix)
        title = str(st.get("title", "")).strip()
        spec = str(st.get("spec", "")).strip()
        if not title:
            raise HelmPlanError(f"subtask[{idx}] missing title")
        low = (title + "\n" + spec).lower()
        if any(m in low for m in _INJECT_MARKERS):
            raise HelmPlanError(f"subtask[{idx}] contains forbidden marker")
        deps = st.get("depends_on_index", [])
        if not isinstance(deps, list):
            raise HelmPlanError(f"subtask[{idx}] depends_on_index must be a list")
        for d in deps:
            if not isinstance(d, int) or d < 0 or d >= idx:
                raise HelmPlanError(f"subtask[{idx}] invalid/cyclic dependency index {d}")
    return plan


def record_helm_decision_error(conn: Any, task_id: str, reason: str) -> tuple[int, bool]:
    """Increment consecutive_decision_errors; block task & kernel if >= 3."""
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE vgl.kernel_state
            SET consecutive_decision_errors = consecutive_decision_errors + 1,
                active_mode = CASE WHEN consecutive_decision_errors + 1 >= 3 THEN 'decision_blocked' ELSE active_mode END,
                updated_at = now()
            WHERE id = 1
            RETURNING consecutive_decision_errors
            """
        )
        row = cur.fetchone()
        errs = int(row[0]) if row else 1
        blocked = errs >= 3
        if blocked:
            cur.execute("UPDATE vgl.nodes SET status = 'blocked', updated_at = now() WHERE id = %s::uuid", (task_id,))
    return errs, blocked


def plan_task_decomposition(
    conn: Any,
    task: dict[str, Any],
    verified_skills: list[dict[str, Any]],
    provider_mode: str | None = None,
) -> dict[str, Any]:
    """Ask Local Helm to decompose a composite task into VGL child tasks + DAG edges."""
    task_id = task["id"]
    tp = task["payload"]
    skill_map = {
        s["payload"]["contract"]["name"]: s["payload"]["contract"]
        for s in verified_skills
        if isinstance((s.get("payload") or {}).get("contract"), dict) and s["payload"]["contract"].get("name")
    }
    skills_desc = "\n".join(
        f"- {s['slug']} (contract={((s.get('payload') or {}).get('contract') or {}).get('name', 'none')})"
        for s in verified_skills[:20]
    )
    req_id = f"helm-{uuid.uuid4().hex}"
    reserve_budget(conn, req_id, "wh", 0.5)
    wh_spent = 0.0
    try:
        provider = build_provider("local" if (provider_mode or "").lower() != "replay" else "replay")
        prompt = (
            f"Decompose task '{task['slug']}' ({task['title']}) into 1..4 ordered subtasks.\n"
            f"Spec: {tp.get('spec', '')}\n"
            f"Available verified skills:\n{skills_desc}\n"
            'Return ONLY JSON: {"action":"decompose","subtasks":[{"slug_suffix":"step1","title":"...","contract_name":"...","spec":"...","depends_on_index":[]}],"final_spec":"..."}'
        )
        inf = provider.complete(
            prompt,
            system="You are AMI-OS Local Helm. Output only strict JSON.",
            json_mode=True,
            max_tokens=700,
        )
        wh_spent = float(inf.energy_wh or 0.0)
        settle_budget(conn, req_id, wh_spent, inf.tokens_in, inf.tokens_out, inf.energy_status)
        raw_text = inf.text.strip()
        if raw_text.startswith("```"):
            raw_text = "\n".join(raw_text.splitlines()[1:-1]).strip()
        plan = validate_helm_plan(json.loads(raw_text))
    except Exception as exc:
        if wh_spent == 0.0:
            settle_budget(conn, req_id, 0.0, 0, 0, "CANCELLED")
        errs, blocked = record_helm_decision_error(conn, task_id, str(exc))
        return {"ok": False, "error": str(exc), "errors": errs, "blocked": blocked, "wh_spent": wh_spent}

    parent_prio = int(tp.get("priority", 50))
    child_ids: list[str] = []
    child_slugs: list[str] = []
    with conn.cursor() as cur:
        cur.execute("UPDATE vgl.kernel_state SET consecutive_decision_errors = 0, updated_at = now() WHERE id = 1")
        for idx, st in enumerate(plan["subtasks"]):
            c_slug = f"{task['slug']}.{st['slug_suffix']}"
            c_name = str(st.get("contract_name") or "").strip()
            c_contract = skill_map.get(c_name) or ({"name": c_name} if c_name else None)
            c_payload = {
                "priority": parent_prio + 2,
                "spec": st.get("spec", st["title"]),
                "input": tp.get("input", {}),
                "local_only": bool(tp.get("local_only")),
            }
            if c_contract:
                c_payload["contract"] = c_contract
            cur.execute(
                """
                INSERT INTO vgl.nodes (kind, slug, title, status, exec_lang, payload)
                VALUES ('task', %s, %s, 'pending', %s, %s::jsonb)
                ON CONFLICT (slug) DO UPDATE SET title = EXCLUDED.title
                RETURNING id::text
                """,
                (c_slug, st["title"], task.get("exec_lang") or "python3", json.dumps(c_payload)),
            )
            cid = cur.fetchone()[0]
            child_ids.append(cid)
            child_slugs.append(c_slug)
            cur.execute(
                "INSERT INTO vgl.edges (src_id, dst_id, rel) VALUES (%s::uuid, %s::uuid, 'DECOMPOSES_TO') ON CONFLICT DO NOTHING",
                (task_id, cid),
            )
            cur.execute(
                "INSERT INTO vgl.edges (src_id, dst_id, rel) VALUES (%s::uuid, %s::uuid, 'DEPENDS_ON') ON CONFLICT DO NOTHING",
                (task_id, cid),
            )
            for dep_i in st.get("depends_on_index", []):
                cur.execute(
                    "INSERT INTO vgl.edges (src_id, dst_id, rel) VALUES (%s::uuid, %s::uuid, 'DEPENDS_ON') ON CONFLICT DO NOTHING",
                    (cid, child_ids[dep_i]),
                )
        final_spec = str(plan.get("final_spec") or tp.get("spec") or "").strip()
        cur.execute(
            """
            UPDATE vgl.nodes
            SET payload = payload || jsonb_build_object('decomposed_children', %s::jsonb, 'spec', %s::text),
                updated_at = now()
            WHERE id = %s::uuid
            """,
            (json.dumps(child_slugs), final_spec, task_id),
        )
    return {"ok": True, "children": child_slugs, "wh_spent": wh_spent}
