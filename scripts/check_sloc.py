#!/usr/bin/env python3
"""Count pure non-blank, non-comment SLOC and enforce kernel budget & naming."""

from __future__ import annotations

import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
MAX_SLOC = 3690

TARGETS = [
    ROOT / "amikernel",
    ROOT / "sql" / "schema.sql",
    ROOT / "sql" / "functions.sql",
    ROOT / "sql" / "homeostasis_shadow.sql",
    ROOT / "systemd",
    ROOT / "scripts" / "bootstrap.sh",
]

NAMING_CHECK_DIRS = [
    ROOT / "amikernel",
    ROOT / "sql",
]

AIOS_PATTERN = re.compile(r"\bAIOS\b")


def iter_files(path: pathlib.Path) -> list[pathlib.Path]:
    if not path.exists():
        return []
    if path.is_file():
        return [path]
    return sorted(p for p in path.rglob("*") if p.is_file() and "__pycache__" not in p.parts)


def count_sloc(file_path: pathlib.Path) -> int:
    suffix = file_path.suffix.lower()
    in_block_comment = False
    sloc = 0
    for raw_line in file_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if suffix == ".sql":
            if in_block_comment:
                if "*/" in line:
                    in_block_comment = False
                continue
            if line.startswith("/*"):
                if "*/" not in line:
                    in_block_comment = True
                continue
            if line.startswith("--"):
                continue
        else:
            if line.startswith("#"):
                continue
        sloc += 1
    return sloc


def main() -> int:
    total = 0
    print("AMI OS SLOC Summary")
    print("=" * 48)
    for target in TARGETS:
        files = iter_files(target)
        target_sloc = sum(count_sloc(f) for f in files)
        total += target_sloc
        rel = target.relative_to(ROOT)
        print(f"{str(rel):<35} {target_sloc:>6} SLOC")

    print("-" * 48)
    print(f"{'TOTAL':<35} {total:>6} / {MAX_SLOC}")

    violations: list[str] = []
    for check_dir in NAMING_CHECK_DIRS:
        for f in iter_files(check_dir):
            text = f.read_text(encoding="utf-8", errors="replace")
            for idx, line in enumerate(text.splitlines(), 1):
                if AIOS_PATTERN.search(line):
                    violations.append(f"{f.relative_to(ROOT)}:{idx}")

    if violations:
        print("\nERROR: Forbidden 'AIOS' self-naming found in:", ", ".join(violations))
        return 1

    if total > MAX_SLOC:
        print(f"\nERROR: SLOC {total} exceeds limit {MAX_SLOC}")
        return 1

    print("\nOK: SLOC within budget and zero 'AIOS' self-naming.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
