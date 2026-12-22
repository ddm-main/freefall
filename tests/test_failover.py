"""Tests for automatic Gemini <-> NVIDIA failover, daily checks, and benchmark."""

from __future__ import annotations

import asyncio
import json
import os
import stat
from pathlib import Path

import httpx
import pytest

from freefall.config import Config
from freefall.providers import failover
from freefall.providers.base import ProviderError
from freefall.types import Message

PRIMARY = "gemini:gemini-3-flash-preview"
SECONDARY = "nvidia:nvidia/nemotron-3.5-super-vl-120b-a12b"


class FakeStreamProvider:
    def __init__(self, spec: str, chunks=(), exc: Exception | None = None, fail_after: int | None = None, space="pixels"):
        self.name = spec
        self.coordinate_space = space
        self.timing = None
        self._chunks = list(chunks)
        self._exc = exc
        self._fail_after = fail_after

    async def stream(self, messages, *, images=(), tools=(), max_tokens=800):
        for i, ch in enumerate(self._chunks):
            if self._fail_after is not None and i == self._fail_after and self._exc is not None:
                raise self._exc
            yield ch
        if self._fail_after is None and self._exc is not None:
            raise self._exc


def test_should_failover_reasons():
    assert failover.should_failover(ProviderError("rate limited", status=429))[0]
    assert failover.should_failover(ProviderError("RESOURCE_EXHAUSTED quota exceeded"))[0]
    assert failover.should_failover(ProviderError("unauthorized", status=401))[0]
    assert failover.should_failover(ProviderError("service unavailable", status=503))[0]
    assert failover.should_failover(httpx.ConnectError("refused"))[0]
    assert failover.should_failover(httpx.ReadTimeout("timed out"))[0]
    assert failover.should_failover(ProviderError("no Gemini API key (set GEMINI_API_KEY)"))[0]
    assert not failover.should_failover(ValueError("bad local argument"))[0]


def test_failover_switches_on_quota_and_updates_state(tmp_path: Path):
    state_file = tmp_path / "failover_state.json"

    def factory(spec, cfg):
        if spec == PRIMARY:
            return FakeStreamProvider(spec, exc=ProviderError("quota exceeded", status=429), space="norm1000")
        return FakeStreamProvider(spec, chunks=["done ", "ok"], space="pixels")

    fp = failover.FailoverProvider(Config(), primary=PRIMARY, secondary=SECONDARY, state_path=state_file, factory=factory)

    async def run():
        out = [d async for d in fp.stream([Message(role="user", content="hi")])]
        return "".join(out)

    assert asyncio.run(run()) == "done ok"
    assert fp.name == SECONDARY
    assert fp.coordinate_space == "pixels"
    state = json.loads(state_file.read_text(encoding="utf-8"))
    assert state["active"] == SECONDARY
    assert "quota" in (state["fallback_reason"] or "")
    mode = stat.S_IMODE(os.stat(state_file).st_mode)
    assert mode == 0o600


def test_no_failover_after_tokens_yielded(tmp_path: Path):
    state_file = tmp_path / "failover_state.json"
    calls = []

    def factory(spec, cfg):
        calls.append(spec)
        return FakeStreamProvider(
            spec,
            chunks=["first", "second"],
            exc=ProviderError("stream reset", status=503),
            fail_after=1,
            space="norm1000",
        )

    fp = failover.FailoverProvider(Config(), primary=PRIMARY, secondary=SECONDARY, state_path=state_file, factory=factory)

    async def run():
        out = []
        async for d in fp.stream([Message(role="user", content="hi")]):
            out.append(d)
        return out

    with pytest.raises(ProviderError, match="stream reset"):
        asyncio.run(run())
    assert calls == [PRIMARY]


def test_both_providers_failing_raises_combined_error(tmp_path: Path):
    state_file = tmp_path / "failover_state.json"

    def factory(spec, cfg):
        return FakeStreamProvider(spec, exc=ProviderError(f"{spec} down", status=503))

    fp = failover.FailoverProvider(Config(), primary=PRIMARY, secondary=SECONDARY, state_path=state_file, factory=factory)

    async def run():
        return [d async for d in fp.stream([Message(role="user", content="hi")])]

    with pytest.raises(ProviderError, match="both primary and backup providers failed"):
        asyncio.run(run())


def test_daily_check_switches_back_to_primary_when_recovered(tmp_path: Path):
    state_file = tmp_path / "failover_state.json"
    failover.save_state(
        {
            "schema": 1,
            "primary": PRIMARY,
            "secondary": SECONDARY,
            "preferred": PRIMARY,
            "active": SECONDARY,
            "fallback_reason": "quota/rate limit (HTTP 429)",
            "last_primary_check": 0.0,
        },
        state_file,
    )

    async def ok_probe(spec, cfg, frame, prompt, timeout_s):
        return {"spec": spec, "ok": True, "total_s": 0.5, "error": None}

    st = asyncio.run(
        failover.daily_check_once(Config(), state_path=state_file, primary=PRIMARY, secondary=SECONDARY, probe_fn=ok_probe, now=1000.0)
    )
    assert st["active"] == PRIMARY
    assert st["fallback_reason"] is None
    assert st["last_primary_check"] == 1000.0


def test_daily_check_stays_on_secondary_when_primary_down(tmp_path: Path):
    state_file = tmp_path / "failover_state.json"

    async def probe(spec, cfg, frame, prompt, timeout_s):
        if spec == PRIMARY:
            return {"spec": spec, "ok": False, "total_s": 1.0, "error": "HTTP 429 quota"}
        return {"spec": spec, "ok": True, "total_s": 0.8, "error": None}

    st = asyncio.run(
        failover.daily_check_once(Config(), state_path=state_file, primary=PRIMARY, secondary=SECONDARY, probe_fn=probe, now=2000.0)
    )
    assert st["active"] == SECONDARY
    assert "429" in (st["fallback_reason"] or "")


def test_benchmark_scoring_and_winner_selection(tmp_path: Path):
    assert failover.score_benchmark_reply("The button is red, centered at (480, 280).")["accurate"] is True
    assert failover.score_benchmark_reply("Red button at (750, 700).")["accurate"] is True
    assert failover.score_benchmark_reply("Blue button at (50, 50).")["accurate"] is False

    state_file = tmp_path / "failover_state.json"

    async def probe_fast_nvidia(spec, cfg, frame, prompt, timeout_s):
        if spec == PRIMARY:
            return {"spec": spec, "ok": True, "accurate": True, "ttft_s": 1.2, "total_s": 2.0, "error": None}
        return {"spec": spec, "ok": True, "accurate": True, "ttft_s": 0.4, "total_s": 0.8, "error": None}

    st = asyncio.run(
        failover.benchmark_pair(
            Config(), state_path=state_file, primary=PRIMARY, secondary=SECONDARY, probe_fn=probe_fast_nvidia
        )
    )
    assert st["preferred"] == SECONDARY
    assert st["active"] == SECONDARY
    assert "faster" in st["last_benchmark"]["reason"]
