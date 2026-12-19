"""Materialization of verified skills into immutable gen/<manifest_hash>/{bin,assets}."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
from pathlib import Path
from typing import Any


class CorruptAttachmentError(RuntimeError):
    """Raised when a skill attachment or manifest fails integrity/path checks."""


def _safe_relpath(rel: str) -> Path:
    if not rel or rel.startswith("/") or ".." in Path(rel).parts:
        raise CorruptAttachmentError(f"Unsafe attachment path: {rel!r}")
    return Path(rel)


def _compute_manifest(skills: list[dict[str, Any]]) -> tuple[str, dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    for sk in sorted(skills, key=lambda s: str(s.get("slug") or s.get("id"))):
        slug = sk.get("slug") or str(sk["id"])
        code = sk.get("code") or ""
        code_sha = hashlib.sha256(code.encode("utf-8")).hexdigest()
        assets = (sk.get("payload") or {}).get("assets") or {}
        asset_hashes: dict[str, str] = {}
        for rel, content in sorted(assets.items()):
            _safe_relpath(rel)
            if isinstance(content, str):
                asset_hashes[rel] = hashlib.sha256(content.encode("utf-8")).hexdigest()
            else:
                raise CorruptAttachmentError(f"Asset {rel!r} must be string")
        entries.append(
            {
                "id": str(sk["id"]),
                "slug": slug,
                "exec_lang": sk.get("exec_lang") or "bash",
                "code_sha256": code_sha,
                "assets": asset_hashes,
            }
        )

    manifest_obj = {"skills": entries}
    canonical = json.dumps(manifest_obj, sort_keys=True, separators=(",", ":"))
    manifest_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]
    manifest_obj["manifest_hash"] = manifest_hash
    return manifest_hash, manifest_obj


def materialize_generation(
    state_dir: str | Path,
    skills: list[dict[str, Any]],
    vgl_call_src: Path | None = None,
) -> tuple[str, Path]:
    """Materialize verified skills into <state_dir>/gen/<manifest_hash>/{bin,assets}."""
    state_path = Path(state_dir)
    gen_root = state_path / "gen"
    gen_root.mkdir(parents=True, exist_ok=True)

    manifest_hash, manifest_obj = _compute_manifest(skills)
    target_dir = gen_root / manifest_hash
    manifest_file = target_dir / "manifest.json"

    if not (target_dir.exists() and manifest_file.exists()):
        tmp_dir = gen_root / f".tmp-{manifest_hash}-{os.getpid()}"
        if tmp_dir.exists():
            shutil.rmtree(tmp_dir)
        bin_dir = tmp_dir / "bin"
        assets_dir = tmp_dir / "assets"
        bin_dir.mkdir(parents=True, exist_ok=True)
        assets_dir.mkdir(parents=True, exist_ok=True)

        # Install vgl-call dispatcher
        if vgl_call_src is None:
            vgl_call_src = Path(__file__).resolve().parent / "vgl-call"
        if vgl_call_src.exists():
            dst_call = bin_dir / "vgl-call"
            shutil.copy2(vgl_call_src, dst_call)
            os.chmod(dst_call, 0o555)

        for sk in skills:
            slug = sk.get("slug") or str(sk["id"])
            _safe_relpath(slug)
            code = sk.get("code") or ""
            sk_path = bin_dir / slug
            sk_path.write_text(code, encoding="utf-8", newline="\n")
            os.chmod(sk_path, 0o555)

            assets = (sk.get("payload") or {}).get("assets") or {}
            for rel, content in assets.items():
                rel_p = _safe_relpath(rel)
                out_p = assets_dir / slug / rel_p
                out_p.parent.mkdir(parents=True, exist_ok=True)
                out_p.write_text(content, encoding="utf-8", newline="\n")
                os.chmod(out_p, 0o444)

        (tmp_dir / "manifest.json").write_text(
            json.dumps(manifest_obj, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
            newline="\n",
        )
        os.chmod(tmp_dir / "manifest.json", 0o444)

        if target_dir.exists():
            shutil.rmtree(tmp_dir)
        else:
            tmp_dir.rename(target_dir)

    # Atomic gen/current symlink update
    current_link = gen_root / "current"
    tmp_link = gen_root / f".current-{os.getpid()}"
    if tmp_link.exists() or tmp_link.is_symlink():
        tmp_link.unlink()
    tmp_link.symlink_to(manifest_hash)
    os.replace(tmp_link, current_link)

    return manifest_hash, target_dir


def verify_generation(gen_dir: Path) -> bool:
    """Verify manifest.json exists and no symlinks exist inside bin/ or assets/."""
    manifest_file = gen_dir / "manifest.json"
    if not manifest_file.exists():
        return False
    for sub in ("bin", "assets"):
        sub_dir = gen_dir / sub
        if not sub_dir.exists():
            return False
        for p in sub_dir.rglob("*"):
            if p.is_symlink():
                raise CorruptAttachmentError(f"Symlink forbidden in {sub}: {p}")
    return True


def ensure_materialized(
    state_dir: str | Path,
    skills: list[dict[str, Any]],
    vgl_call_src: Path | None = None,
) -> tuple[str, Path]:
    """Ensure gen/current is valid; re-materialize in <1s if wiped or corrupt."""
    gen_root = Path(state_dir) / "gen"
    current_link = gen_root / "current"
    manifest_hash, _ = _compute_manifest(skills)
    expected_dir = gen_root / manifest_hash

    if current_link.is_symlink() and expected_dir.exists():
        try:
            if verify_generation(expected_dir):
                return manifest_hash, expected_dir
        except CorruptAttachmentError:
            shutil.rmtree(expected_dir, ignore_errors=True)

    return materialize_generation(state_dir, skills, vgl_call_src=vgl_call_src)
