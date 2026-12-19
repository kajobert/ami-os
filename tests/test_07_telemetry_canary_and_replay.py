"""Test 07: Telemetry hash chain and RecordReplayProvider determinism."""

from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from amikernel.providers import RecordReplayProvider
from amikernel.telemetry_export import _assert_clean_event, export_telemetry
from tests.helpers import connect_test_db, get_test_dsn, reset_and_load_schema


class TestTelemetryCanaryAndReplay(unittest.TestCase):
    def test_record_replay_provider_deterministic_without_api_key(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fixture = Path(tmp) / "replay.jsonl"
            fixture.write_text(
                json.dumps({"text": "#!/usr/bin/env bash\necho hi\n", "tokens_in": 10, "tokens_out": 5, "cost_usd": 0.001}) + "\n",
                encoding="utf-8",
                newline="\n",
            )
            p1 = RecordReplayProvider(fixture, mode="replay")
            p2 = RecordReplayProvider(fixture, mode="replay")
            r1 = p1.complete("prompt")
            r2 = p2.complete("prompt")
            self.assertEqual(r1.text, r2.text)
            self.assertEqual(r1.tokens_in, 10)
            self.assertEqual(r1.cost_usd, 0.001)

    def test_telemetry_export_hash_chain(self) -> None:
        try:
            conn = connect_test_db()
        except Exception as exc:
            self.skipTest(f"PostgreSQL unavailable: {exc}")
            return

        with conn:
            reset_and_load_schema(conn)
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO vgl.tick_journal (mode, outcome, summary, duration_ms) VALUES ('sleep', 'IDLE', 'ok', 12)"
                )
            conn.commit()
        conn.close()

        with tempfile.TemporaryDirectory() as tmp:
            run_file, events_file = export_telemetry(dsn=get_test_dsn(), out_dir=tmp)
            self.assertTrue(run_file.exists())
            self.assertTrue(events_file.exists())
            lines = [json.loads(l) for l in events_file.read_text(encoding="utf-8").splitlines() if l.strip()]
            self.assertGreaterEqual(len(lines), 1)
            prev = "0" * 64
            for ev in lines:
                self.assertEqual(ev["prev_hash"], prev)
                check = {k: v for k, v in ev.items() if k != "event_hash"}
                expected = hashlib.sha256(json.dumps(check, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
                self.assertEqual(ev["event_hash"], expected)
                prev = ev["event_hash"]


if __name__ == "__main__":
    unittest.main()
