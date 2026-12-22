"""Automatic provider failover (Gemini primary <-> NVIDIA fallback), daily
primary health check, and synthetic speed/accuracy benchmark.

State is stored in `~/.freefall/failover_state.json` (mode 0600, atomic write).
API keys are never written to disk, logged, or included in errors.
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import re
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import AsyncIterator, Callable, Sequence

import httpx
from PIL import Image, ImageDraw

from ..config import Config, split_spec
from ..redact import error_text
from ..types import Frame, Message, ToolSpec
from .base import ProviderError, StreamTiming

PRIMARY_DEFAULT = "gemini:gemini-3-flash-preview"
SECONDARY_DEFAULT = "nvidia:nvidia/nemotron-3.5-super-vl-120b-a12b"
DAILY_INTERVAL_S = 24 * 3600
HOURLY_TICK_S = 3600
BENCH_TIMEOUT_S = 25.0
PROBE_TIMEOUT_S = 15.0
STATE_PATH = Path.home() / ".freefall" / "failover_state.json"

FAILOVER_HTTP_STATUS = frozenset({401, 402, 403, 404, 410, 429, 500, 502, 503, 504})
_QUOTA_WORDS = ("quota", "rate limit", "rate_limit", "resource_exhausted", "too many requests", "billing", "credit")
_AUTH_WORDS = ("api key", "api_key", "unauthorized", "permission denied", "invalid key")
_COORD_PAIR = re.compile(r"\(?\s*(\d{1,4})\s*,\s*(\d{1,4})\s*\)?")


def _now_ts() -> float:
    return time.time()


def _iso(ts: float | None = None) -> str:
    return datetime.fromtimestamp(_now_ts() if ts is None else ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _log(msg: str) -> None:
    print(f"failover: {msg}", file=sys.stderr, flush=True)


def pair_for(config: Config) -> tuple[str, str]:
    """Return (primary_spec, secondary_spec) for the Gemini <-> NVIDIA pair."""
    primary = PRIMARY_DEFAULT
    secondary = SECONDARY_DEFAULT
    vendor, _ = split_spec(config.provider)
    if vendor == "gemini":
        primary = config.provider
    elif vendor == "nvidia":
        secondary = config.provider
    return primary, secondary


def is_pair_available(config: Config) -> bool:
    """True when both GEMINI_API_KEY and NVIDIA_API_KEY are available."""
    return bool(config.api_key("gemini") and config.api_key("nvidia"))


def should_failover(exc: BaseException) -> tuple[bool, str]:
    """Return (True, short_reason) when switching to the backup key can recover."""
    if isinstance(exc, (httpx.TimeoutException, httpx.ConnectError, httpx.ReadError, httpx.RemoteProtocolError)):
        return True, f"unreachable ({type(exc).__name__})"
    if isinstance(exc, OSError):
        return True, f"unreachable ({type(exc).__name__})"
    status = getattr(exc, "status", None)
    text = str(exc).lower()
    if status == 429 or any(w in text for w in _QUOTA_WORDS):
        return True, f"quota/rate limit ({f'HTTP {status}' if status else 'limit'})"
    if status in (401, 402, 403) or any(w in text for w in _AUTH_WORDS):
        return True, f"auth/billing ({f'HTTP {status}' if status else 'key refused'})"
    if status in FAILOVER_HTTP_STATUS:
        return True, f"provider error (HTTP {status})"
    if isinstance(exc, ProviderError) and ("no gemini api key" in text or "no nvidia api key" in text):
        return True, "missing key"
    return False, ""


def _default_state(primary: str = PRIMARY_DEFAULT, secondary: str = SECONDARY_DEFAULT) -> dict:
    return {
        "schema": 1,
        "primary": primary,
        "secondary": secondary,
        "preferred": primary,
        "active": primary,
        "fallback_reason": None,
        "last_primary_check": 0.0,
        "last_primary_check_at": None,
        "last_switch_at": None,
        "last_benchmark": None,
    }


def load_state(path: Path | None = None, primary: str = PRIMARY_DEFAULT, secondary: str = SECONDARY_DEFAULT) -> dict:
    p = path or STATE_PATH
    base = _default_state(primary, secondary)
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            base.update(raw)
    except (OSError, ValueError):
        pass
    # Keep configured pair in sync while preserving preferred/active if they match.
    base["primary"] = primary
    base["secondary"] = secondary
    if base.get("preferred") not in (primary, secondary):
        base["preferred"] = primary
    if base.get("active") not in (primary, secondary):
        base["active"] = base["preferred"]
    return base


def save_state(state: dict, path: Path | None = None) -> None:
    p = path or STATE_PATH
    p.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    data = json.dumps(state, indent=2, sort_keys=True) + "\n"
    fd, tmp = tempfile.mkstemp(prefix=".failover-", suffix=".tmp", dir=p.parent)
    try:
        os.chmod(tmp, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fd = -1
            fh.write(data)
        os.replace(tmp, p)
    finally:
        if fd >= 0:
            os.close(fd)
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass


def _synthetic_frame() -> Frame:
    """Synthetic 640x400 image with a red SUBMIT button centered at (480, 280).
    Never captures or uses the user's screen."""
    img = Image.new("RGB", (640, 400), (245, 247, 250))
    d = ImageDraw.Draw(img)
    d.rectangle([40, 40, 600, 90], fill=(220, 226, 235))
    d.text((60, 58), "Freefall Test Window", fill=(20, 20, 20))
    d.rectangle([400, 250, 560, 310], fill=(220, 50, 50))
    d.text((455, 274), "SUBMIT", fill=(255, 255, 255))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=85)
    return Frame(jpeg=buf.getvalue(), width=640, height=400, t=0.0, seq=1)


def score_benchmark_reply(text: str) -> dict:
    """Check whether the reply identifies 'red' and center coords near (480, 280)
    in pixels or (750, 700) on the 0-1000 normalized grid."""
    low = (text or "").lower()
    color_ok = "red" in low
    coord_ok = False
    best_dist: float | None = None
    for m in _COORD_PAIR.finditer(text or ""):
        x, y = int(m.group(1)), int(m.group(2))
        d_px = ((x - 480) ** 2 + (y - 280) ** 2) ** 0.5
        d_norm = ((x - 750) ** 2 + (y - 700) ** 2) ** 0.5
        d_min = min(d_px, d_norm)
        if best_dist is None or d_min < best_dist:
            best_dist = d_min
        if d_px <= 90 or d_norm <= 130:
            coord_ok = True
    return {
        "color_ok": color_ok,
        "coord_ok": coord_ok,
        "accurate": color_ok and coord_ok,
        "coord_error": round(best_dist, 1) if best_dist is not None else None,
    }


def _choose_winner(primary: str, secondary: str, results: dict[str, dict]) -> tuple[str, str]:
    """Return (winner_spec, reason). Keeps primary (Gemini) on close ties."""
    rp = results.get(primary, {})
    rs = results.get(secondary, {})
    p_ok, s_ok = bool(rp.get("ok")), bool(rs.get("ok"))
    p_acc, s_acc = bool(rp.get("accurate")), bool(rs.get("accurate"))
    p_t = rp.get("total_s") if p_ok else None
    s_t = rs.get("total_s") if s_ok else None

    if p_ok and not s_ok:
        return primary, "only primary reachable"
    if s_ok and not p_ok:
        return secondary, f"primary unavailable ({rp.get('error') or 'failed'})"
    if not p_ok and not s_ok:
        return primary, "both unavailable; keeping primary default"
    if p_acc and not s_acc:
        return primary, "primary answered accurately while secondary did not"
    if s_acc and not p_acc:
        return secondary, "secondary answered accurately while primary did not"
    # Both ok and same accuracy tier: compare latency with 0.15s tie grace favoring primary.
    if p_t is not None and s_t is not None:
        if s_t + 0.15 < p_t:
            return secondary, f"secondary faster ({s_t:.2f}s vs {p_t:.2f}s)"
        return primary, f"primary faster or tied ({p_t:.2f}s vs {s_t:.2f}s)"
    return primary, "primary default"


async def _probe_stream(spec: str, config: Config, frame: Frame | None, prompt: str, timeout_s: float) -> dict:
    from . import get_provider

    msgs = [
        Message(role="system", content="Answer concisely in one short line."),
        Message(role="user", content=prompt),
    ]
    t0 = time.monotonic()
    ttft: float | None = None
    chunks: list[str] = []
    try:
        provider = get_provider(spec, config)

        async def _run() -> None:
            nonlocal ttft
            async for delta in provider.stream(msgs, images=[frame] if frame else (), max_tokens=80):
                if delta:
                    if ttft is None and delta.strip():
                        ttft = time.monotonic() - t0
                    chunks.append(delta)

        await asyncio.wait_for(_run(), timeout=timeout_s)
        total = time.monotonic() - t0
        reply = "".join(chunks).strip().replace("\n", " ")
        out: dict = {
            "spec": spec,
            "ok": bool(reply),
            "ttft_s": round(ttft, 3) if ttft is not None else None,
            "total_s": round(total, 3),
            "reply": reply[:160],
            "error": None if reply else "empty reply",
        }
        if frame is not None:
            out.update(score_benchmark_reply(reply))
        return out
    except Exception as exc:
        total = time.monotonic() - t0
        return {
            "spec": spec,
            "ok": False,
            "ttft_s": None,
            "total_s": round(total, 3),
            "reply": "",
            "accurate": False,
            "error": error_text(exc, limit=200),
            "status": getattr(exc, "status", None),
        }


async def benchmark_pair(
    config: Config,
    *,
    state_path: Path | None = None,
    primary: str | None = None,
    secondary: str | None = None,
    probe_fn: Callable | None = None,
) -> dict:
    """Benchmark primary (Gemini) and secondary (NVIDIA) on a synthetic vision
    task and promote the faster accurate one as preferred/active."""
    def_p, def_s = pair_for(config)
    p_spec = primary or def_p
    s_spec = secondary or def_s
    frame = _synthetic_frame()
    prompt = "What color is the SUBMIT button and its center (x, y) in this 640x400 image? One short line."
    fn = probe_fn or _probe_stream

    rp, rs = await asyncio.gather(
        fn(p_spec, config, frame, prompt, BENCH_TIMEOUT_S),
        fn(s_spec, config, frame, prompt, BENCH_TIMEOUT_S),
    )
    results = {p_spec: rp, s_spec: rs}
    winner, reason = _choose_winner(p_spec, s_spec, results)
    now = _now_ts()
    state = load_state(state_path, p_spec, s_spec)
    state["preferred"] = winner
    state["active"] = winner
    state["fallback_reason"] = None if winner == p_spec else reason
    state["last_primary_check"] = now
    state["last_primary_check_at"] = _iso(now)
    state["last_switch_at"] = _iso(now)
    state["last_benchmark"] = {
        "at": _iso(now),
        "winner": winner,
        "reason": reason,
        "results": results,
    }
    save_state(state, state_path)
    _log(
        f"benchmark complete -> active={winner} ({reason}) | "
        f"{p_spec}: ok={rp['ok']} acc={rp.get('accurate')} t={rp['total_s']}s | "
        f"{s_spec}: ok={rs['ok']} acc={rs.get('accurate')} t={rs['total_s']}s"
    )
    return state


async def daily_check_once(
    config: Config,
    *,
    state_path: Path | None = None,
    primary: str | None = None,
    secondary: str | None = None,
    probe_fn: Callable | None = None,
    now: float | None = None,
) -> dict:
    """Check if primary (Gemini) is reachable and switch back if it works;
    otherwise keep/switch to secondary (NVIDIA)."""
    def_p, def_s = pair_for(config)
    p_spec = primary or def_p
    s_spec = secondary or def_s
    fn = probe_fn or _probe_stream
    ts = _now_ts() if now is None else now
    state = load_state(state_path, p_spec, s_spec)

    rp = await fn(p_spec, config, None, "Reply with OK.", PROBE_TIMEOUT_S)
    old_active = state["active"]
    if rp.get("ok"):
        state["active"] = p_spec if state.get("preferred") == p_spec or state["active"] == s_spec else state["preferred"]
        # Honor user requirement: daily check switches back to Gemini (primary) when working,
        # unless preferred was explicitly set to secondary by a faster+accurate benchmark.
        if state.get("preferred") == p_spec:
            state["active"] = p_spec
        state["fallback_reason"] = None
        if state["active"] != old_active:
            state["last_switch_at"] = _iso(ts)
        _log(f"daily check: primary {p_spec} OK ({rp['total_s']}s) -> active={state['active']}")
    else:
        rs = await fn(s_spec, config, None, "Reply with OK.", PROBE_TIMEOUT_S)
        reason = rp.get("error") or "primary check failed"
        if rs.get("ok"):
            state["active"] = s_spec
            state["fallback_reason"] = f"primary unavailable ({reason})"
            if state["active"] != old_active:
                state["last_switch_at"] = _iso(ts)
            _log(f"daily check: primary {p_spec} down ({reason}); using {s_spec} ({rs['total_s']}s)")
        else:
            state["fallback_reason"] = f"primary down ({reason}); secondary down ({rs.get('error') or 'failed'})"
            _log(f"daily check: both {p_spec} and {s_spec} unavailable")
    state["last_primary_check"] = ts
    state["last_primary_check_at"] = _iso(ts)
    save_state(state, state_path)
    return state


async def daily_loop(config: Config, state_path: Path | None = None, tick_s: float = HOURLY_TICK_S) -> None:
    """Background task run inside `freefall serve` when both keys are present."""
    p_spec, s_spec = pair_for(config)
    try:
        state = load_state(state_path, p_spec, s_spec)
        if not state.get("last_benchmark"):
            await benchmark_pair(config, state_path=state_path, primary=p_spec, secondary=s_spec)
        elif _now_ts() - float(state.get("last_primary_check") or 0.0) >= DAILY_INTERVAL_S:
            await daily_check_once(config, state_path=state_path, primary=p_spec, secondary=s_spec)
        while True:
            await asyncio.sleep(tick_s)
            state = load_state(state_path, p_spec, s_spec)
            if _now_ts() - float(state.get("last_primary_check") or 0.0) >= DAILY_INTERVAL_S:
                await daily_check_once(config, state_path=state_path, primary=p_spec, secondary=s_spec)
    except asyncio.CancelledError:
        return
    except Exception as exc:
        _log(f"daily loop error: {error_text(exc, limit=200)}")


class FailoverProvider:
    """Wraps primary (Gemini) and secondary (NVIDIA) providers with automatic
    per-turn failover before the first streamed token."""

    supports_images = True
    supports_audio_in = False

    def __init__(
        self,
        config: Config,
        *,
        primary: str | None = None,
        secondary: str | None = None,
        state_path: Path | None = None,
        factory: Callable | None = None,
    ):
        def_p, def_s = pair_for(config)
        self.config = config
        self.primary_spec = primary or def_p
        self.secondary_spec = secondary or def_s
        self.state_path = state_path
        self._factory = factory
        self.timing = StreamTiming()
        state = load_state(self.state_path, self.primary_spec, self.secondary_spec)
        self.name: str = state["active"]
        self.coordinate_space: str | None = self._space_for(self.name)

    def _build(self, spec: str):
        if self._factory is not None:
            return self._factory(spec, self.config)
        from . import get_provider

        return get_provider(spec, self.config)

    @staticmethod
    def _space_for(spec: str) -> str:
        from ..commands import NORM1000, model_space

        vendor, model = split_spec(spec)
        if vendor == "gemini":
            return NORM1000
        return model_space(model)

    def _order(self) -> list[str]:
        state = load_state(self.state_path, self.primary_spec, self.secondary_spec)
        active = state["active"]
        other = self.secondary_spec if active == self.primary_spec else self.primary_spec
        # Daily primary check: if on fallback and >= 24h elapsed, retry primary first.
        if active != self.primary_spec and _now_ts() - float(state.get("last_primary_check") or 0.0) >= DAILY_INTERVAL_S:
            return [self.primary_spec, active]
        return [active, other]

    def _record_success(self, spec: str, switched_from: str | None, reason: str | None) -> None:
        state = load_state(self.state_path, self.primary_spec, self.secondary_spec)
        now = _now_ts()
        changed = state["active"] != spec
        state["active"] = spec
        if spec == self.primary_spec:
            state["fallback_reason"] = None
            state["last_primary_check"] = now
            state["last_primary_check_at"] = _iso(now)
        elif reason:
            state["fallback_reason"] = reason
            state["last_primary_check"] = now
            state["last_primary_check_at"] = _iso(now)
        if changed:
            state["last_switch_at"] = _iso(now)
            _log(f"switched {switched_from or 'previous'} -> {spec}" + (f" ({reason})" if reason else ""))
        save_state(state, self.state_path)

    async def warm(self) -> None:
        return None

    async def stream(
        self,
        messages: list[Message],
        *,
        images: Sequence[Frame] = (),
        tools: Sequence[ToolSpec] = (),
        max_tokens: int = 800,
    ) -> AsyncIterator[str]:
        order = self._order()
        errors: list[str] = []
        first_reason: str | None = None
        for idx, spec in enumerate(order):
            self.name = spec
            self.coordinate_space = self._space_for(spec)
            self.timing = StreamTiming()
            yielded = False
            try:
                provider = self._build(spec)
                self.coordinate_space = getattr(provider, "coordinate_space", self.coordinate_space)
                async for delta in provider.stream(messages, images=images, tools=tools, max_tokens=max_tokens):
                    self.timing = getattr(provider, "timing", self.timing)
                    if delta:
                        yielded = True
                        yield delta
                self.timing = getattr(provider, "timing", self.timing)
                self._record_success(spec, order[0] if idx > 0 else None, first_reason)
                return
            except Exception as exc:
                if yielded:
                    raise
                ok, reason = should_failover(exc)
                errors.append(f"{spec}: {error_text(exc, limit=180)}")
                if idx == 0 and ok and len(order) > 1:
                    first_reason = reason
                    _log(f"{spec} failed ({reason}); failing over to {order[1]}")
                    continue
                if idx == 0:
                    raise
                raise ProviderError(
                    f"both primary and backup providers failed ({'; '.join(errors)})",
                    status=getattr(exc, "status", None),
                ) from exc


def status_report(config: Config, state_path: Path | None = None) -> dict:
    p_spec, s_spec = pair_for(config)
    state = load_state(state_path, p_spec, s_spec)
    return {
        "pair_available": is_pair_available(config),
        "primary": p_spec,
        "secondary": s_spec,
        "preferred": state.get("preferred"),
        "active": state.get("active"),
        "fallback_reason": state.get("fallback_reason"),
        "last_primary_check_at": state.get("last_primary_check_at"),
        "last_switch_at": state.get("last_switch_at"),
        "last_benchmark": state.get("last_benchmark"),
    }


def cmd_failover(args) -> int:
    from ..config import load_config

    cfg = load_config()
    action = getattr(args, "failover_cmd", "status")
    if action == "benchmark":
        out = asyncio.run(benchmark_pair(cfg))
    elif action == "check":
        out = asyncio.run(daily_check_once(cfg))
    else:
        out = status_report(cfg)
    if getattr(args, "json", False):
        print(json.dumps(out, indent=2, sort_keys=True))
    else:
        print(f"Active:    {out.get('active')}")
        print(f"Preferred: {out.get('preferred')}")
        print(f"Primary:   {out.get('primary')}")
        print(f"Secondary: {out.get('secondary')}")
        if out.get("fallback_reason"):
            print(f"Reason:    {out['fallback_reason']}")
        if out.get("last_primary_check_at"):
            print(f"Checked:   {out['last_primary_check_at']}")
        bench = out.get("last_benchmark")
        if isinstance(bench, dict):
            print(f"Benchmark: winner={bench.get('winner')} ({bench.get('reason')}) at {bench.get('at')}")
            for spec, r in (bench.get("results") or {}).items():
                print(
                    f"  - {spec}: ok={r.get('ok')} accurate={r.get('accurate')} "
                    f"ttft={r.get('ttft_s')}s total={r.get('total_s')}s"
                    + (f" error={r['error']}" if r.get("error") else "")
                )
    return 0


def add_parser(sub) -> None:
    f = sub.add_parser("failover", help="automatic Gemini <-> NVIDIA failover, daily check, and speed/accuracy benchmark")
    fsub = f.add_subparsers(dest="failover_cmd", required=True)
    for name, desc in (
        ("status", "show active provider, fallback reason, and last benchmark"),
        ("check", "check primary provider now and switch back if healthy"),
        ("benchmark", "compare Gemini vs NVIDIA speed and accuracy on a synthetic image"),
    ):
        sp = fsub.add_parser(name, help=desc)
        sp.add_argument("--json", action="store_true", help="print JSON")
        sp.set_defaults(func=cmd_failover)
