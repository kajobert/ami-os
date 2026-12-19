"""Test 04: Opaque verifier isolation and verified fact provenance."""

from __future__ import annotations

import unittest
from pathlib import Path

from tests.helpers import connect_test_db, reset_and_load_schema

ROOT = Path(__file__).resolve().parent.parent


class TestOpaqueVerifierAndFacts(unittest.TestCase):
    def test_hands_prompt_excludes_verifier_hints(self) -> None:
        runner_src = (ROOT / "amikernel" / "runner.py").read_text(encoding="utf-8")
        self.assertNotIn("verify_cmd_hint", runner_src)
        self.assertNotIn("verify_code", runner_src.split("prompt = (")[1].split("provider.complete")[0])

    def test_verifier_secrets_opaque_to_amios_hands(self) -> None:
        try:
            conn = connect_test_db()
        except Exception as exc:
            self.skipTest(f"PostgreSQL unavailable: {exc}")
            return

        with conn:
            reset_and_load_schema(conn)
            with conn.cursor() as cur:
                cur.execute("SELECT 1 FROM pg_roles WHERE rolname = 'amios_hands'")
                if not cur.fetchone():
                    conn.close()
                    self.skipTest("Role amios_hands not configured in test DB")
                    return
                cur.execute("SET LOCAL ROLE amios_hands")
                with self.assertRaises(Exception):
                    cur.execute("SELECT verify_code FROM vgl.verifier_secrets")
            conn.rollback()
        conn.close()


if __name__ == "__main__":
    unittest.main()
