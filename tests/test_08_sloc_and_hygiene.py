"""Test 08: SLOC budget (<= 3690), zero AIOS self-naming, zero SemVer strings."""

from __future__ import annotations

import re
import unittest
from pathlib import Path

from scripts.check_sloc import MAX_SLOC, TARGETS, count_sloc, iter_files, main as check_sloc_main

ROOT = Path(__file__).resolve().parent.parent
SEMVER_RE = re.compile(r"\bv\d+\.\d+(?:\.\d+)?\b")


class TestSlocAndHygiene(unittest.TestCase):
    def test_sloc_within_budget_and_no_aios(self) -> None:
        self.assertEqual(check_sloc_main(), 0)
        total = sum(count_sloc(f) for t in TARGETS for f in iter_files(t))
        self.assertLessEqual(total, MAX_SLOC)

    def test_no_semver_in_kernel_or_sql(self) -> None:
        violations: list[str] = []
        for d in (ROOT / "amikernel", ROOT / "sql"):
            for f in iter_files(d):
                for idx, line in enumerate(f.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                    if SEMVER_RE.search(line):
                        violations.append(f"{f.relative_to(ROOT)}:{idx}")
        self.assertEqual(violations, [], f"SemVer found in: {violations}")


if __name__ == "__main__":
    unittest.main()
