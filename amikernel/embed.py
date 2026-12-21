"""Pure-stdlib 369-dim VGL embedder (Qwen3-Embedding-0.6B MRL 369d + deterministic fallback)."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import urllib.request
from typing import Any

EMBED_DIM = 369
_WORD_RE = re.compile(r"[a-z0-9_]+")


def l2_normalize_369(vec: list[float]) -> list[float]:
    """Slice or pad vector to 369 dims and L2-normalize."""
    raw = [float(x) for x in vec[:EMBED_DIM]]
    if len(raw) < EMBED_DIM:
        raw.extend([0.0] * (EMBED_DIM - len(raw)))
    norm = math.sqrt(sum(x * x for x in raw))
    if norm <= 1e-12:
        return [0.0] * EMBED_DIM
    return [x / norm for x in raw]


def deterministic_embed_369(text: str) -> list[float]:
    """Deterministic 369-dim signed feature-hash embedding (word + 3-gram features)."""
    acc = [0.0] * EMBED_DIM
    words = _WORD_RE.findall((text or "").lower())
    for w in words:
        features = [(w, 1.0)]
        if len(w) >= 3:
            for i in range(len(w) - 2):
                features.append((w[i : i + 3], 0.35))
        for tok, weight in features:
            h = hashlib.blake2b(tok.encode("utf-8"), digest_size=8).digest()
            bucket = int.from_bytes(h[:4], "little") % EMBED_DIM
            sign = 1.0 if (h[4] & 1) == 0 else -1.0
            acc[bucket] += sign * weight
    return l2_normalize_369(acc)


def build_node_embed_text(
    kind: str,
    slug: str | None,
    title: str,
    payload: dict[str, Any] | None,
) -> str:
    """Build canonical text representation of a VGL node for 369d embedding."""
    p = payload or {}
    c = p.get("contract") or {}
    in_s = json.dumps(c.get("input_schema") or {}, sort_keys=True)
    out_s = json.dumps(c.get("output_schema") or {}, sort_keys=True)
    cname = c.get("name") or ""
    spec = p.get("spec") or ""
    return f"kind:{kind}\ntitle:{title}\ncontract:{cname}\nin:{in_s}\nout:{out_s}\nspec:{spec}"


def embed_text_369(
    text: str,
    role: str = "node",
    mode: str | None = None,
) -> tuple[list[float], str]:
    """Embed text into 369d L2-normalized vector via local llama-server or deterministic fallback."""
    m = (mode or os.environ.get("AMI_EMBED_MODE", "auto")).strip().lower()
    if m == "deterministic":
        return deterministic_embed_369(text), "deterministic-369"

    formatted = (
        "Instruct: Given a task specification and typed I/O schema, retrieve the matching executable skill.\nQuery: "
        + text
        if role == "query"
        else text
    )
    url = os.environ.get("AMI_EMBED_URL", "http://127.0.0.1:8081/v1/embeddings")
    try:
        req = urllib.request.Request(
            url,
            data=json.dumps({"input": formatted}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        if "data" in data and data["data"]:
            raw_vec = data["data"][0]["embedding"]
        elif "embedding" in data:
            raw_vec = data["embedding"]
        else:
            raise ValueError("Missing embedding in response")
        if len(raw_vec) < EMBED_DIM:
            raise ValueError(f"Expected >= {EMBED_DIM} dims, got {len(raw_vec)}")
        return l2_normalize_369(raw_vec), "qwen3-embedding-0.6b-mrl369"
    except Exception as exc:
        if m == "local":
            raise RuntimeError(f"Local embedding service failed: {exc}") from exc
        return deterministic_embed_369(text), "deterministic-369"


def vector_literal(vec: list[float]) -> str:
    """Format 369d float list as PostgreSQL pgvector literal."""
    return "[" + ",".join(f"{x:.6f}" for x in vec) + "]"


def backfill_missing_embeddings(conn: Any, mode: str | None = None) -> int:
    """Backfill 369d embeddings for all vgl.nodes rows where embedding IS NULL."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT id::text, kind, slug, title, payload FROM vgl.nodes WHERE embedding IS NULL"
        )
        rows = cur.fetchall()
        updated = 0
        for row in rows:
            node_id, kind, slug, title, payload = row[0], row[1], row[2], row[3], row[4] or {}
            txt = build_node_embed_text(kind, slug, title, payload)
            vec, _ = embed_text_369(txt, role="node", mode=mode)
            cur.execute(
                "UPDATE vgl.nodes SET embedding = %s::vector(369) WHERE id = %s::uuid",
                (vector_literal(vec), node_id),
            )
            updated += 1
    return updated
