"""Test 03: >4000 char code rejection and verified skill immutability."""

from __future__ import annotations

import unittest

from amikernel.gates import PreflightError, preflight_candidate_code
from tests.helpers import connect_test_db, reset_and_load_schema


class TestSkillImmutabilityAndLimits(unittest.TestCase):
    def test_code_over_4000_chars_rejected(self) -> None:
        long_code = "#!/usr/bin/env bash\n" + ("# " + "a" * 98 + "\n") * 41
        self.assertGreater(len(long_code), 4000)
        with self.assertRaises(PreflightError):
            preflight_candidate_code(long_code, "bash")

    def test_verified_skill_overwrite_blocked_by_trigger(self) -> None:
        try:
            conn = connect_test_db()
        except Exception as exc:
            self.skipTest(f"PostgreSQL unavailable: {exc}")
            return

        with conn:
            reset_and_load_schema(conn)
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO vgl.nodes (kind, slug, title, status, code, exec_lang)
                    VALUES ('skill', 'immutable-skill', 'Immutable', 'verified', '#!/usr/bin/env bash\necho 1\n', 'bash')
                    RETURNING id
                    """
                )
                skill_id = cur.fetchone()[0]
            conn.commit()

            with self.assertRaises(Exception):
                with conn.cursor() as cur:
                    cur.execute(
                        "UPDATE vgl.nodes SET code = '#!/usr/bin/env bash\necho 2\n' WHERE id = %s",
                        (skill_id,),
                    )
                conn.commit()
            conn.rollback()
        conn.close()


if __name__ == "__main__":
    unittest.main()
