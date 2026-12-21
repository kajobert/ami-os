"""Inference providers for AMI-OS: OpenRouter, Local (powercap Wh), RecordReplay, Offline."""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


class OfflineViolationError(RuntimeError):
    """Raised when an LLM call is attempted in OfflineProvider mode."""


def classify_paradigm(model_id: str, mode: str = "") -> str:
    """Classify model architecture paradigm for multi-paradigm benchmark metadata."""
    if mode == "offline":
        return "local_vgl"
    if mode == "replay":
        return "replay_fixture"
    m = (model_id or "").lower()
    if any(tok in m for tok in ("mercury", "diffusion", "llada", "dlm", "dream-7b")):
        return "dllm"
    if any(tok in m for tok in ("lfm", "liquid")):
        return "liquid"
    if any(tok in m for tok in ("mamba", "granite-4", "rwkv")):
        return "ssm_recurrent"
    return "transformer"


@dataclass
class InferenceResult:
    text: str
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: float = 0.0
    energy_wh: float | None = None
    energy_status: str = "SETTLED"  # SETTLED or UNKNOWN
    model_id: str = "unknown"
    paradigm: str = "transformer"
    raw: dict[str, Any] = field(default_factory=dict)


class InferenceProvider(ABC):
    """Abstract base class for all inference providers."""

    @abstractmethod
    def complete(
        self,
        prompt: str,
        system: str = "",
        json_mode: bool = False,
        max_tokens: int = 1024,
    ) -> InferenceResult:
        raise NotImplementedError


class OfflineProvider(InferenceProvider):
    """Strict 0-LLM provider that raises OfflineViolationError on any call."""

    def complete(
        self,
        prompt: str,
        system: str = "",
        json_mode: bool = False,
        max_tokens: int = 1024,
    ) -> InferenceResult:
        raise OfflineViolationError("Inference attempted while AMI_PROVIDER_MODE=offline")


class OpenRouterProvider(InferenceProvider):
    """OpenRouter /v1/chat/completions provider with decision fallback."""

    def __init__(
        self,
        api_key: str | None = None,
        model: str | None = None,
        base_url: str = "https://openrouter.ai/api/v1/chat/completions",
        timeout_s: int = 60,
    ) -> None:
        self.api_key = api_key or os.environ.get("OPENROUTER_API_KEY", "")
        if not self.api_key:
            key_file = Path(os.environ.get("AMI_OPENROUTER_KEY_FILE", "/etc/ami-os/openrouter.key"))
            try:
                if key_file.is_file():
                    self.api_key = key_file.read_text(encoding="utf-8").strip()
            except OSError:
                pass
        self.model = model or os.environ.get("AMI_OPENROUTER_MODEL", "openai/gpt-5.4-mini")
        self.base_url = base_url
        self.timeout_s = timeout_s

    def complete(
        self,
        prompt: str,
        system: str = "",
        json_mode: bool = False,
        max_tokens: int = 1024,
    ) -> InferenceResult:
        if not self.api_key:
            raise RuntimeError("OPENROUTER_API_KEY is not set")

        messages = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})

        body: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "max_tokens": max_tokens,
        }
        if json_mode:
            body["response_format"] = {"type": "json_object"}

        req = urllib.request.Request(
            self.base_url,
            data=json.dumps(body).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            # Fallback without response_format if model rejects json_mode
            if json_mode and exc.code in (400, 422):
                body.pop("response_format", None)
                req2 = urllib.request.Request(
                    self.base_url,
                    data=json.dumps(body).encode("utf-8"),
                    headers={
                        "Authorization": f"Bearer {self.api_key}",
                        "Content-Type": "application/json",
                    },
                    method="POST",
                )
                with urllib.request.urlopen(req2, timeout=self.timeout_s) as resp2:
                    data = json.loads(resp2.read().decode("utf-8"))
            else:
                raise

        text = data["choices"][0]["message"]["content"]
        usage = data.get("usage") or {}
        tok_in = int(usage.get("prompt_tokens", 0))
        tok_out = int(usage.get("completion_tokens", 0))
        cost = float(usage.get("cost", 0.0) or 0.0)
        return InferenceResult(
            text=text,
            tokens_in=tok_in,
            tokens_out=tok_out,
            cost_usd=cost,
            energy_wh=0.0,
            energy_status="SETTLED",
            model_id=self.model,
            paradigm=classify_paradigm(self.model),
            raw=data,
        )


def _read_powercap_state() -> tuple[int | None, int | None]:
    """Read Intel/AMD RAPL energy_uj and max_energy_range_uj if readable."""
    base = Path("/sys/class/powercap/intel-rapl:0")
    try:
        ej = int((base / "energy_uj").read_text(encoding="utf-8").strip())
        mx = int((base / "max_energy_range_uj").read_text(encoding="utf-8").strip())
        return ej, mx
    except (OSError, ValueError):
        return None, None


def _read_hwmon_power_uw() -> int | None:
    """Read first readable hwmon power1_input or power1_average in microwatts."""
    for name in ("power1_input", "power1_average"):
        for p in sorted(Path("/sys/class/hwmon").glob(f"hwmon*/{name}")):
            try:
                val = int(p.read_text(encoding="utf-8").strip())
                if val > 0:
                    return val
            except (OSError, ValueError):
                continue
    return None


def _compute_energy_wh(
    uj0: int | None,
    uj1: int | None,
    max_uj: int | None,
    uw0: int | None,
    uw1: int | None,
    dt_s: float,
) -> tuple[float | None, str]:
    """Compute energy in Wh with RAPL wraparound handling and hwmon PPT fallback."""
    rapl_wh: float | None = None
    if uj0 is not None and uj1 is not None and dt_s < 4.0:
        delta = (uj1 - uj0) if uj1 >= uj0 else ((max_uj - uj0 + uj1) if max_uj and max_uj > uj0 else 0)
        if delta > 0:
            rapl_wh = round(delta / 3_600_000_000.0, 6)

    hwmon_wh: float | None = None
    if (uw0 or uw1) and dt_s > 0.0:
        w0 = (uw0 if uw0 is not None else uw1) or 0
        w1 = (uw1 if uw1 is not None else uw0) or 0
        avg_w = (w0 + w1) / 2_000_000.0
        if avg_w > 0.0:
            hwmon_wh = round((avg_w * dt_s) / 3600.0, 6)

    if rapl_wh is not None and rapl_wh > 0.0:
        if hwmon_wh is not None and rapl_wh > hwmon_wh * 2.5:
            return hwmon_wh, "SETTLED"
        return rapl_wh, "SETTLED"
    if hwmon_wh is not None and hwmon_wh > 0.0:
        return hwmon_wh, "SETTLED"
    return None, "UNKNOWN"


class LocalProvider(InferenceProvider):
    """Local OpenAI-compatible inference provider with powercap/hwmon Wh metering."""

    def __init__(
        self,
        base_url: str | None = None,
        model: str | None = None,
        timeout_s: int = 120,
    ) -> None:
        self.base_url = base_url or os.environ.get(
            "AMI_LOCAL_LLM_URL", "http://127.0.0.1:8080/v1/chat/completions"
        )
        self.model = model or os.environ.get("AMI_LOCAL_MODEL", "qwen3-4b-instruct")
        self.timeout_s = timeout_s

    def complete(
        self,
        prompt: str,
        system: str = "",
        json_mode: bool = False,
        max_tokens: int = 1024,
    ) -> InferenceResult:
        t0 = time.monotonic()
        uj0, max_uj = _read_powercap_state()
        uw0 = _read_hwmon_power_uw()
        messages = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})

        body: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "max_tokens": max_tokens,
        }
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        req = urllib.request.Request(
            self.base_url,
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
            data = json.loads(resp.read().decode("utf-8"))

        dt_s = max(0.0, time.monotonic() - t0)
        uj1, _ = _read_powercap_state()
        uw1 = _read_hwmon_power_uw()
        energy_wh, energy_status = _compute_energy_wh(uj0, uj1, max_uj, uw0, uw1, dt_s)

        text = data["choices"][0]["message"]["content"]
        usage = data.get("usage") or {}
        return InferenceResult(
            text=text,
            tokens_in=int(usage.get("prompt_tokens", 0)),
            tokens_out=int(usage.get("completion_tokens", 0)),
            cost_usd=0.0,
            energy_wh=energy_wh,
            energy_status=energy_status,
            model_id=self.model,
            paradigm=classify_paradigm(self.model),
            raw=data,
        )


class RecordReplayProvider(InferenceProvider):
    """Deterministic record/replay provider backed by a JSONL fixture file."""

    def __init__(self, fixture_path: str | Path, mode: str = "replay") -> None:
        self.fixture_path = Path(fixture_path)
        self.mode = mode
        self._records: list[dict[str, Any]] = []
        self._idx = 0
        if self.mode == "replay" and self.fixture_path.exists():
            for line in self.fixture_path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    self._records.append(json.loads(line))

    def complete(
        self,
        prompt: str,
        system: str = "",
        json_mode: bool = False,
        max_tokens: int = 1024,
    ) -> InferenceResult:
        if self._idx >= len(self._records):
            raise RuntimeError(f"RecordReplayProvider exhausted at index {self._idx}")
        rec = self._records[self._idx]
        self._idx += 1
        rec_model = rec.get("model_id", "replay")
        return InferenceResult(
            text=rec.get("text", ""),
            tokens_in=int(rec.get("tokens_in", 0)),
            tokens_out=int(rec.get("tokens_out", 0)),
            cost_usd=float(rec.get("cost_usd", 0.0)),
            energy_wh=rec.get("energy_wh", 0.0),
            energy_status=rec.get("energy_status", "SETTLED"),
            model_id=rec_model,
            paradigm=classify_paradigm(rec_model, "replay"),
            raw=rec,
        )


def build_provider(mode: str | None = None) -> InferenceProvider:
    """Factory for InferenceProvider based on AMI_PROVIDER_MODE."""
    m = (mode or os.environ.get("AMI_PROVIDER_MODE", "openrouter")).strip().lower()
    if m == "offline":
        return OfflineProvider()
    if m == "local":
        return LocalProvider()
    if m == "replay":
        fixture = os.environ.get("AMI_REPLAY_FIXTURE", "replay.jsonl")
        return RecordReplayProvider(fixture, mode="replay")
    return OpenRouterProvider()
