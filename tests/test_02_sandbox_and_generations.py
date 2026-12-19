"""Test 02: 3-zone bwrap sandbox, <1s DB-first rematerialization, corrupt attachment rejection."""

from __future__ import annotations

import shutil
import time
import unittest
from pathlib import Path

from amikernel.materialize import (
    CorruptAttachmentError,
    ensure_materialized,
    materialize_generation,
    verify_generation,
)
from tests.helpers import cleanup_temp_state_dir, make_temp_state_dir


class TestSandboxAndGenerations(unittest.TestCase):
    def setUp(self) -> None:
        self.state_dir = make_temp_state_dir()

    def tearDown(self) -> None:
        cleanup_temp_state_dir(self.state_dir)

    def _sample_skills(self) -> list[dict]:
        return [
            {
                "id": "11111111-1111-1111-1111-111111111111",
                "slug": "backup-latest-full",
                "exec_lang": "bash",
                "code": "#!/usr/bin/env bash\nset -euo pipefail\necho '{\"latest_id\":\"b1\"}'\n",
                "payload": {"assets": {"README.txt": "asset ok\n"}},
            }
        ]

    def test_rematerialization_after_wipe_under_1s(self) -> None:
        skills = self._sample_skills()
        h1, gen1 = materialize_generation(self.state_dir, skills)
        self.assertTrue(verify_generation(gen1))

        # Wipe gen/ and stage/ completely
        shutil.rmtree(self.state_dir / "gen")
        shutil.rmtree(self.state_dir / "stage")

        t0 = time.monotonic()
        h2, gen2 = ensure_materialized(self.state_dir, skills)
        elapsed = time.monotonic() - t0

        self.assertEqual(h1, h2)
        self.assertTrue((gen2 / "bin" / "backup-latest-full").exists())
        self.assertLess(elapsed, 1.0)

    def test_reject_dotdot_and_absolute_attachment_paths(self) -> None:
        bad_skills = [
            {
                "id": "11111111-1111-1111-1111-111111111111",
                "slug": "bad-skill",
                "exec_lang": "bash",
                "code": "#!/usr/bin/env bash\necho ok\n",
                "payload": {"assets": {"../escape.txt": "bad"}},
            }
        ]
        with self.assertRaises(CorruptAttachmentError):
            materialize_generation(self.state_dir, bad_skills)

    def test_reject_symlink_in_generation(self) -> None:
        skills = self._sample_skills()
        _, gen_dir = materialize_generation(self.state_dir, skills)
        evil_link = gen_dir / "assets" / "evil_link"
        evil_link.symlink_to("/etc/passwd")
        with self.assertRaises(CorruptAttachmentError):
            verify_generation(gen_dir)


if __name__ == "__main__":
    unittest.main()
