"""Test 05: vgl-call composition, AMI_CALL_DEPTH <= 8, cycle detection, trace log."""

from __future__ import annotations

import os
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VGL_CALL = ROOT / "amikernel" / "vgl-call"


class TestVglCallComposition(unittest.TestCase):
    def test_vgl_call_enforces_depth_and_cycle_logic(self) -> None:
        src = VGL_CALL.read_text(encoding="utf-8")
        self.assertIn("AMI_CALL_DEPTH", src)
        self.assertIn("-gt 8", src)
        self.assertIn("AMI_CALL_STACK", src)
        self.assertIn("AMI_CALL_TRACE_FILE", src)
        self.assertIn("/gen/bin/$SKILL_SLUG", src)

    def test_vgl_call_runtime_depth_and_cycle_if_bash(self) -> None:
        if os.name == "nt":
            self.skipTest("bash vgl-call runtime test runs on Linux CI")
            return
        env_depth = dict(os.environ, AMI_CALL_DEPTH="8")
        res = subprocess.run(
            ["bash", str(VGL_CALL), "dummy-skill"],
            env=env_depth,
            capture_output=True,
            text=True,
        )
        self.assertEqual(res.returncode, 3)

        env_cycle = dict(os.environ, AMI_CALL_DEPTH="1", AMI_CALL_STACK="alpha:dummy-skill")
        res2 = subprocess.run(
            ["bash", str(VGL_CALL), "dummy-skill"],
            env=env_cycle,
            capture_output=True,
            text=True,
        )
        self.assertEqual(res2.returncode, 4)


if __name__ == "__main__":
    unittest.main()
