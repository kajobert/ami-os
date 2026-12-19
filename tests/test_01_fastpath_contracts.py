"""Test 01: FastPath deterministic contract matching & 0-token offline execution."""

from __future__ import annotations

import unittest

from amikernel.contracts import (
    ContractValidationError,
    match_pinned_skill,
    validate_contract_io,
)
from amikernel.providers import OfflineProvider, OfflineViolationError


class TestFastPathContracts(unittest.TestCase):
    def _sample_skill(self, slug: str = "backup-latest-full") -> dict:
        return {
            "id": "11111111-1111-1111-1111-111111111111",
            "slug": slug,
            "code": "#!/usr/bin/env bash\necho ok\n",
            "exec_lang": "bash",
            "payload": {
                "contract": {
                    "name": "backup.find_latest_full@v1",
                    "input_schema": {"backups": "list"},
                    "output_schema": {"latest_id": "string"},
                }
            },
        }

    def test_match_pinned_skill_by_contract(self) -> None:
        skill = self._sample_skill()
        task_payload = {
            "contract": {"name": "backup.find_latest_full@v1"},
            "input": {"backups": []},
        }
        matched, status = match_pinned_skill(task_payload, [skill])
        self.assertEqual(status, "MATCH")
        self.assertIsNotNone(matched)
        self.assertEqual(matched["slug"], "backup-latest-full")

    def test_match_ambiguous_returns_ambiguous(self) -> None:
        s1 = self._sample_skill("skill-a")
        s2 = self._sample_skill("skill-b")
        s2["id"] = "22222222-2222-2222-2222-222222222222"
        task_payload = {"contract": {"name": "backup.find_latest_full@v1"}}
        matched, status = match_pinned_skill(task_payload, [s1, s2])
        self.assertEqual(status, "AMBIGUOUS")
        self.assertIsNone(matched)

    def test_match_miss_returns_miss(self) -> None:
        skill = self._sample_skill()
        task_payload = {"contract": {"name": "other.contract@v1"}}
        matched, status = match_pinned_skill(task_payload, [skill])
        self.assertEqual(status, "MISS")
        self.assertIsNone(matched)

    def test_offline_provider_raises_on_inference(self) -> None:
        provider = OfflineProvider()
        with self.assertRaises(OfflineViolationError):
            provider.complete("hello")

    def test_contract_io_validation(self) -> None:
        contract = {
            "name": "backup.find_latest_full@v1",
            "input_schema": {"backups": "list"},
            "output_schema": {"latest_id": "string"},
        }
        validate_contract_io(
            contract,
            task_input={"backups": [{"id": "b1"}]},
            task_output={"latest_id": "b1"},
        )
        with self.assertRaises(ContractValidationError):
            validate_contract_io(contract, task_output={"latest_id": 123})


if __name__ == "__main__":
    unittest.main()
