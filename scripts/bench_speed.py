"""Speed benchmark: from the end of speech to what the user sees.

    .venv/bin/python scripts/bench_speed.py                 # 30 runs per scenario, seed 1
    .venv/bin/python scripts/bench_speed.py --runs 5 --scenario search
    PYTHONPATH=/other/checkout/src .venv/bin/python scripts/bench_speed.py --label before

No microphone, no screen, no model, no network. Each run plays a spoken
request from tests/fixtures/voice-bench (committed WAVs made with macOS
`say`) through the brain's real wire: the
binary PCM path a client mic uses, then `input.audio.end`. The brain is the
real Hub, Session, Brain and safety gate in this process. The speech-to-text,
the planner (fake:scripted) and the decider (fake) are stand-ins with fixed,
seeded latencies, and the client is a simulated FixtureApp (a search
field, a Search button and a result label, rendered with PIL), so every number
is a property of Freefall's own pipeline under those stated latencies, not of
any model or Mac.

Clocks, all on the client, measured from the end of speech (the last voiced
20 ms frame of the WAV, as it was sent):

  endpoint     the client said the utterance ended (input.audio.end)
  feedback     the first thing the overlay can show for this request: a
               status label, a pointer target, ink, a confirmation or a
               written answer
  pointer      the first feedback that shows where an action will land (a
               target the overlay can fly to, or ink)
  action       the client acknowledged the first command that acts
               (click, type, press, scroll, ...)
  answer       the first written answer (`say`)
  done         the task's final state reached the client

The end of speech is found with an energy endpoint (audio/vad.py, the
hands-free path) run over the same chunks the client sends. `--endpoint
release:MS` instead releases the talk keys MS after the end of speech, the
push-to-talk path.

Every random choice (simulated latency jitter, background noise) comes from
`--seed`, so two runs of the same command and brain print the same table up to
event-loop scheduling noise.
"""

from __future__ import annotations

import argparse
import array
import asyncio
import json
import os
import platform
import random
import shutil
import struct
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
FIX = ROOT / "tests" / "fixtures" / "voice-bench"
RATE = 24000  # the wire's PCM rate
CHUNK_S = 0.04  # the Mac client's default chunk
HEADER = struct.Struct(">BdI")
ACTS = {"click", "double", "right", "type", "press", "scroll", "drag", "focus", "open", "hold", "release", "key"}
# The simulated FixtureApp, in frame pixels (x0 y0 x1 y1).
W, H = 872, 576
BANNER = (0, H - 96, W, H)  # --busy-screen: an animated banner, not in the accessibility table

# Frames handed to a model in this process (the planner, and the decider for
# risk, completion and stale-plan questions): what a cloud model would be
# sent. Counted where the fake model, the fake decider and Codex take their
# images (count_model_frames), so the brain itself is unchanged.
MODEL_FRAMES = {"planner": 0, "decider": 0}


def count_model_frames():
    """Count images at the model calls of this process; returns the undo."""
    from freefall.decide.fake import FakeDecider
    from freefall.providers.chatgpt import ChatGPTProvider
    from freefall.providers.fake import FakeProvider

    saved = [(FakeProvider, "stream", FakeProvider.stream), (ChatGPTProvider, "stream", ChatGPTProvider.stream)]
    saved.append((FakeDecider, "decide", FakeDecider.decide))
    for cls, _, orig in saved[:2]:

        def stream(self, messages, *, images=(), _orig=orig, **kw):
            MODEL_FRAMES["planner"] += len(images)
            return _orig(self, messages, images=images, **kw)

        cls.stream = stream
    orig_decide = FakeDecider.decide

    async def decide(self, questions, *, images=(), **kw):
        MODEL_FRAMES["decider"] += len(images)
        return await orig_decide(self, questions, images=images, **kw)

    FakeDecider.decide = decide

    def undo() -> None:
        for cls, name, orig in saved:
            setattr(cls, name, orig)

    return undo


FIELD = (40, 120, 652, 168)
BUTTON = (668, 120, 800, 168)


def pct(xs: list[float], q: float) -> float | None:
    """Linear-interpolated percentile, or None for no values."""
    xs = sorted(x for x in xs if x is not None)
    if not xs:
        return None
    k = (len(xs) - 1) * q
    lo = int(k)
    hi = min(lo + 1, len(xs) - 1)
    return xs[lo] + (xs[hi] - xs[lo]) * (k - lo)


@dataclass(frozen=True)
class Scenario:
    name: str
    transcript: str  # what the stand-in speech-to-text returns
    script: str  # the scripted planner's replies (one turn per "---")
    expect: str  # how success is checked: "search", "answer", "scroll", "find"


SCENARIOS = {
    s.name: s
    for s in (
        Scenario(
            "search",
            "Type Jev into the search field, then press the Search button.",
            'type #1 "Jev"\npress #2\n---\ndone "searched for Jev"\n',
            "search",
        ),
        Scenario(
            "answer",
            "What does the result label say?",
            'say "It says No search yet."\ndone "answered"\n',
            "answer",
        ),
        Scenario("scroll", "Scroll down.", 'done "nothing to do"\n', "scroll"),
        Scenario("find", "Open the find bar.", 'press cmd+f\n---\ndone "find bar open"\n', "find"),
        Scenario(
            "click",
            "Click the Search button.",
            f'click {(BUTTON[0] + BUTTON[2]) // 2} {(BUTTON[1] + BUTTON[3]) // 2}\n---\ndone "clicked Search"\n',
            "click",
        ),
    )
}


class BenchFixture:
    """A simulated FixtureApp: a search field, a Search button and a result
    label rendered with PIL, its accessibility table, a find bar and a
    scroll offset. Commands change its state like the real app would."""

    def __init__(self):
        self.query = ""
        self.result = "No search yet"
        self.focused = False
        self.find_open = False
        self.scrolled = 0
        self.busy = False  # --busy-screen
        self.tick = 0

    def render(self) -> bytes:
        im = Image.new("RGB", (W, H), (236, 236, 236))
        d = ImageDraw.Draw(im)
        d.text((40, 60), "Fixture", fill=(0, 0, 0))
        d.rectangle(FIELD, fill=(255, 255, 255), outline=(60, 120, 255) if self.focused else (180, 180, 180), width=2)
        d.text((FIELD[0] + 8, FIELD[1] + 16), self.query or "Search", fill=(0, 0, 0) if self.query else (150, 150, 150))
        d.rectangle(BUTTON, fill=(60, 120, 255))
        d.text((BUTTON[0] + 40, BUTTON[1] + 16), "Search", fill=(255, 255, 255))
        d.text((40, 220), self.result, fill=(0, 0, 0))
        if self.scrolled:  # the page moved: the brain checks a scroll on the next frame
            d.text((40, 260), f"Scrolled {self.scrolled}", fill=(0, 0, 0))
        if self.busy:  # a live banner (a video, a ticker): pixels change, the accessibility table does not
            d.rectangle(BANNER, fill=(30, 30, 40))
            d.rectangle((0, BANNER[1], (self.tick * 53) % W, BANNER[1] + 12), fill=(255, 170, 0))
            d.text((24, BANNER[1] + 40), f"LIVE {self.tick}", fill=(255, 255, 255))
        buf = BytesIO()
        im.save(buf, "JPEG", quality=70)
        return buf.getvalue()

    def elements(self) -> list[dict]:
        """What the client's AX read returns for this fixture (ax.elements)."""

        def box(r):
            return dict(x=r[0], y=r[1], w=r[2] - r[0], h=r[3] - r[1])

        return [
            dict(
                n=1,
                role="AXTextField",
                placeholder="Search",
                id="search-field",
                **({"value": self.query} if self.query else {}),
                **box(FIELD),
            ),
            dict(n=2, role="AXButton", title="Search", id="search-button", **box(BUTTON)),
            dict(n=3, role="AXStaticText", value=self.result, id="result-label", **box((40, 220, 400, 236))),
        ]

    def search(self) -> None:
        self.result = f"Results for {self.query}" if self.query else "Type something first"

    def apply(self, line: str) -> bool:
        """Run one command line; True when the picture changed."""
        parts = line.split()
        if not parts:
            return False
        if parts[0] == "press" and len(parts) > 1 and parts[1] in ("cmd+f", "ctrl+f"):
            changed = not self.find_open
            self.find_open = True
            return changed
        if parts[0] == "scroll":
            self.scrolled += 1
            return True
        before = (self.query, self.result, self.focused)
        if len(parts) > 1 and parts[1].startswith("#"):  # element command: press #N, type #N "...", focus #N
            n = int(parts[1][1:])
            if parts[0] in ("press", "focus", "type") and n == 1:
                self.focused = True
            if parts[0] == "type" and n == 1:
                self.query += line.split(" ", 2)[2].strip().strip('"')
            if parts[0] == "press" and n == 2:
                self.focused = False
                self.search()
        elif parts[0] == "click":
            x, y = int(parts[1]), int(parts[2])
            inside = lambda r: r[0] <= x <= r[2] and r[1] <= y <= r[3]  # noqa: E731
            self.focused = inside(FIELD)
            if inside(BUTTON):
                self.search()
        elif parts[0] == "type" and self.focused:
            self.query += line.split(" ", 1)[1].strip().strip('"')
        elif parts[0] == "press" and parts[1] == "return" and self.focused:
            self.search()
        return (self.query, self.result, self.focused) != before


class BenchSTT:
    """Stand-in speech-to-text: the scenario's transcript after a fixed delay."""

    name = "bench"

    def __init__(self, text: str, delay_s: float):
        self.text, self.delay_s = text, delay_s

    async def transcribe(self, pcm: bytes, rate: int) -> str:
        await asyncio.sleep(self.delay_s)
        return self.text


def load_pcm(name: str) -> bytes:
    from freefall.audio import read_wav
    from freefall.audio.sources import resample

    pcm, rate = read_wav(FIX / f"{name}.wav")
    return resample(pcm, rate, RATE)


def last_voiced_s(pcm: bytes, rate: int = RATE, threshold_db: float = -40.0) -> float:
    """End of the last voiced 20 ms frame (bench_live's definition of speech end)."""
    from freefall.audio.vad import rms_dbfs

    step = rate // 50 * 2
    end = 0.0
    for i in range(0, len(pcm), step):
        if rms_dbfs(pcm[i : i + step]) > threshold_db:
            end = min(len(pcm), i + step) / 2 / rate
    return end


def noise(n_samples: int, rng: random.Random, level: int = 30) -> bytes:
    """Quiet room noise (about -60 dBFS), seeded."""
    return array.array("h", (int(rng.gauss(0, level)) for _ in range(n_samples))).tobytes()


def mix_noise(pcm: bytes, rng: random.Random) -> bytes:
    a = array.array("h")
    a.frombytes(pcm)
    n = array.array("h")
    n.frombytes(noise(len(a), rng))
    return array.array("h", (max(-32768, min(32767, x + y)) for x, y in zip(a, n, strict=True))).tobytes()


def make_endpointer(spec: str):
    """A callable fed each sent chunk; True once the utterance has ended."""
    if spec.startswith("release:"):
        return None
    from freefall.audio.vad import EnergyVAD

    vad = EnergyVAD(rate=RATE)
    return lambda chunk: any(e.kind == "end" for e in vad.feed(chunk))


def fan(n_samples: int, rng: random.Random, level: float = 600.0) -> bytes:
    """Steady low-passed noise, about -35 dBFS: a fan or hum close to the mic."""
    out = array.array("h")
    lp = 0.0
    for _ in range(n_samples):
        lp = 0.9 * lp + 0.1 * rng.gauss(0, 1)
        out.append(max(-32768, min(32767, int(lp * level * 4.4))))
    return out.tobytes()


def replay_cases() -> dict[str, tuple[bytes, bytes]]:
    """name -> (what the mic hears, the speech alone): every bench request,
    plus "Scroll down" followed by a fan and by a cough."""
    from freefall.audio import read_wav
    from freefall.audio.sources import resample

    cases = {p.stem: (load_pcm(p.stem),) * 2 for p in sorted(FIX.glob("*.wav"))}
    scroll = load_pcm("scroll")
    cough_pcm, cough_rate = read_wav(ROOT / "tests" / "fixtures" / "voice" / "cough.wav")
    gap = b"\0\0" * int(RATE * 0.3)
    cases["scroll+cough"] = (scroll + gap + resample(cough_pcm, cough_rate, RATE), scroll)
    cases["scroll+fan"] = (scroll, scroll)  # the fan is added per run, after the speech
    return cases


def replay(args) -> dict:
    """End of speech only: feed each case through audio/vad.py's EnergyVAD in
    40 ms chunks (no realtime, no brain) with seeded room noise and a 3 s tail.
    Records when it ended relative to the last voiced sample of the speech, and
    whether it ended before that (a cut-off: the rest of the request is lost)."""
    from freefall.audio.vad import EnergyVAD

    rng = random.Random(args.seed)
    step = int(RATE * CHUNK_S) * 2
    out: dict = {}
    for name, (heard, speech) in replay_cases().items():
        speech_end = last_voiced_s(speech)
        runs = []
        for _ in range(args.runs):
            pcm = mix_noise(heard, rng)
            tail_n = RATE * 3
            tail = fan(tail_n, rng) if name == "scroll+fan" else noise(tail_n, rng)
            pcm += tail
            vad = EnergyVAD(rate=RATE)
            end_s = None
            for i in range(0, len(pcm), step):
                if any(e.kind == "end" for e in vad.feed(pcm[i : i + step])):
                    end_s = min(len(pcm), i + step) / 2 / RATE
                    break
            runs.append(
                {
                    "endpoint_ms": None if end_s is None else round((end_s - speech_end) * 1000),
                    "cut_off": end_s is not None and end_s < speech_end,
                    "no_end": end_s is None,
                }
            )
        out[name] = runs
    return out


def replay_table(results: dict) -> str:
    rows = [
        "| audio | endpoint p50 / p95 | cut off early | no end within 3 s |",
        "|---|---:|---:|---:|",
    ]
    for name, runs in results.items():
        xs = [r["endpoint_ms"] for r in runs if r["endpoint_ms"] is not None and not r["cut_off"]]
        m, p = pct(xs, 0.5), pct(xs, 0.95)
        cell = "-" if m is None else f"{m:.0f} / {p:.0f}"
        cut = sum(r["cut_off"] for r in runs)
        never = sum(r["no_end"] for r in runs)
        rows.append(f"| {name} | {cell} | {cut}/{len(runs)} | {never}/{len(runs)} |")
    return "\n".join(rows)


def make_codex_stub(folder: Path) -> tuple[Path, Path]:
    """A `codex` executable that is tests/codex_stub.py (no model, no network),
    and the settings file it loads. Freefall gives Codex a trimmed
    environment, so the settings travel in that file. BENCH_CODEX_START_MS
    delays `app-server` before it answers: a cold start of that length."""
    folder.mkdir(parents=True, exist_ok=True)
    settings = folder / "settings.json"
    settings.write_text("{}")
    exe = folder / "codex"
    exe.write_text(
        f"#!{sys.executable}\nimport json, os, runpy, sys, time\n"
        f"os.environ.update(json.load(open({str(settings)!r}, encoding='utf-8')))\n"
        "if sys.argv[1:2] == ['app-server']:\n"
        "    time.sleep(float(os.environ.get('BENCH_CODEX_START_MS') or 0) / 1000)\n"
        f"runpy.run_path({str(ROOT / 'tests' / 'codex_stub.py')!r}, run_name='__main__')\n",
        encoding="utf-8",
    )
    exe.chmod(0o755)
    return exe, settings


async def one_run(port: int, sc: Scenario, pcm: bytes, speech_end_s: float, args, rng: random.Random) -> dict:
    from websockets.asyncio.client import connect
    from websockets.exceptions import ConnectionClosed

    fx = BenchFixture()
    fx.busy = args.busy_screen
    t0 = time.monotonic()
    seq = 0
    marks: dict[str, float] = {}
    said: list[str] = []
    acted: list[str] = []
    final: dict = {}
    done = asyncio.Event()

    def mark(key: str) -> None:
        marks.setdefault(key, time.monotonic())

    async with connect(f"ws://127.0.0.1:{port}/v1/session", max_size=8 << 20) as ws:

        async def event(kind, **data):
            await ws.send(
                json.dumps(dict(type=kind, id=uuid.uuid4().hex, session="", ts=time.monotonic() - t0, data=data))
            )

        last_table: list = [None, None]

        async def send_table(frame_seq):
            await asyncio.sleep(args.ax_ms / 1000)
            els = fx.elements()
            if els == last_table[1]:
                await event("ax.elements", table=last_table[0], frame_seq=frame_seq, frame=[W, H], unchanged=True)
                return
            last_table[:] = [f"e{frame_seq}", els]
            await event("ax.elements", table=last_table[0], frame_seq=frame_seq, frame=[W, H], elements=els)

        async def frame(changed):
            nonlocal seq
            seq += 1
            await ws.send(HEADER.pack(1, time.monotonic() - t0, seq) + fx.render())
            await event("media.frame.meta", seq=seq, width=W, height=H, display=1, scale=2.0, changed_rect=changed)
            spawn(send_table(seq))

        background: set[asyncio.Task] = set()

        def spawn(coro) -> None:
            async def quiet():
                try:
                    await coro
                except ConnectionClosed:
                    pass  # the run ended while this frame or table was on its way

            task = asyncio.create_task(quiet())
            background.add(task)
            task.add_done_callback(background.discard)

        async def heartbeat():
            while True:
                await asyncio.sleep(1.0)
                await frame([])

        async def banner():
            """--busy-screen: the banner moves every --busy-ms, a large changed area."""
            while True:
                await asyncio.sleep(args.busy_ms / 1000)
                fx.tick += 1
                await frame([BANNER[0], BANNER[1], BANNER[2] - BANNER[0], BANNER[3] - BANNER[1]])

        async def later_frame():
            await asyncio.sleep(args.render_ms / 1000)
            await frame([0, 0, W, H // 2])

        async def speak():
            """Stream the request in real time, then end it like the client would."""
            await asyncio.sleep(0.3)
            step = int(RATE * CHUNK_S) * 2
            endpoint = make_endpointer(args.endpoint)
            release_s = speech_end_s + float(args.endpoint.split(":", 1)[1]) / 1000 if endpoint is None else None
            start = time.monotonic()
            marks["speech_end"] = start + speech_end_s
            i = 0
            tail = noise(step // 2, rng)
            while True:
                at = start + i * CHUNK_S
                await asyncio.sleep(max(0.0, at - time.monotonic()))
                chunk = pcm[i * step : (i + 1) * step] or tail
                await ws.send(HEADER.pack(2, time.monotonic() - t0, i + 1) + chunk)
                i += 1
                sent_s = i * CHUNK_S
                if endpoint is not None and endpoint(chunk) and sent_s >= speech_end_s:
                    break
                if release_s is not None and sent_s >= release_s:
                    break
                if sent_s > len(pcm) / 2 / RATE + 5:
                    break  # the endpoint never fired: end it anyway (counted below)
            mark("endpoint")
            await event("input.audio.end")

        await event(
            "session.create",
            client="bench-speed",
            displays=[],
            modes=["dry-run", "background"],
            mode="background",
            input_backend="sim",
            target_app="FixtureSim",
        )
        await frame([0, 0, W, H])
        hb = asyncio.create_task(heartbeat())
        busy = asyncio.create_task(banner()) if args.busy_screen else None
        talker = None
        try:
            async with asyncio.timeout(args.timeout):
                async for raw in ws:
                    if isinstance(raw, bytes):
                        continue  # spoken replies (off by default) are not a written answer
                    msg = json.loads(raw)
                    kind, data = msg["type"], msg["data"]
                    if kind == "session.created":
                        talker = asyncio.create_task(speak())
                        continue
                    if "endpoint" not in marks:
                        continue  # nothing before the request counts as feedback for it
                    if kind == "computer.label.updated" and data.get("label") not in ("Listening", "Paused"):
                        mark("feedback")
                    elif kind in ("ink.draw", "confirm.request"):
                        mark("feedback")
                        if kind == "ink.draw":
                            mark("pointer")
                    elif kind == "computer.safety.started":
                        if data.get("target"):
                            mark("feedback")
                            mark("pointer")
                    elif kind == "say":
                        mark("feedback")
                        mark("answer")
                        said.append(data.get("text", ""))
                    elif kind == "computer.commands":
                        mark("feedback")
                        if any(c.get("target") for c in data["cmds"]):
                            mark("pointer")
                        for c in data["cmds"]:
                            await asyncio.sleep(args.exec_ms / 1000)
                            verb = c["line"].split()[0]
                            if verb == "open":
                                # The simulated Mac has no app or folder by any name, as
                                # the real client answers for one it cannot find.
                                result = dict(cmd_id=c["cmd_id"], ok=False, error="open_not_found")
                                changed = False
                            else:
                                result = dict(cmd_id=c["cmd_id"], ok=True, at=time.monotonic() - t0)
                                changed = fx.apply(c["line"])
                            await event("computer.command.results", results=[result])
                            if verb in ACTS and result["ok"]:
                                mark("action")
                                acted.append(c["line"])
                            if changed:
                                spawn(later_frame())
                    if kind == "confirm.request":
                        await event("confirm.reply", confirm_id=data["confirm_id"], approved=True)
                    elif kind == "task.updated" and data.get("state") in ("done", "stopped"):
                        if data.get("title") == sc.transcript:
                            final.update(data)
                            mark("done")
                            done.set()
                            break
                    elif kind == "error" and data.get("code") in ("audio", "audio_busy", "audio_empty"):
                        final.update(state="error", note=data.get("message"))
                        break
        except TimeoutError:
            final.setdefault("state", "timeout")
        finally:
            for task in [hb, busy, talker, *background]:
                if task:
                    task.cancel()

    ok = (
        final.get("state") == "done"
        and {
            "search": fx.result == "Results for Jev",
            "answer": any("No search yet" in s for s in said),
            "scroll": fx.scrolled > 0,
            "find": fx.find_open,
            "click": fx.result != "No search yet",
        }[sc.expect]
    )
    end = marks.get("speech_end")

    def since(key):
        return None if end is None or key not in marks else round((marks[key] - end) * 1000)

    return {
        "ok": bool(ok),
        "state": final.get("state"),
        "endpoint_ms": since("endpoint"),
        "feedback_ms": since("feedback"),
        "pointer_ms": since("pointer"),
        "action_ms": since("action"),
        "answer_ms": since("answer"),
        "done_ms": since("done"),
        "acted": acted,
    }


async def _run_all(args) -> dict:
    from freefall.config import load_config
    from freefall.server import Hub
    from freefall.server import session as session_mod
    from websockets.asyncio.server import serve

    for k in [k for k in os.environ if k.endswith("_API_KEY")]:
        del os.environ[k]  # nothing in this process can call a model
    scratch = Path(args.scratch).resolve()  # absolute: Freefall trusts only an absolute Codex path
    runs_dir = scratch / f"speed-{args.label}"
    shutil.rmtree(runs_dir, ignore_errors=True)
    scratch.mkdir(parents=True, exist_ok=True)
    try:
        from freefall.server import dispatch

        dispatch.SCRIPTED_VENDORS.clear()  # this process drives only the simulated fixture
    except (ImportError, AttributeError):
        pass
    rng = random.Random(args.seed)
    stt_holder: dict = {}
    session_mod.make_stt = lambda spec, cfg: stt_holder["stt"]  # the stand-in, for this process only
    overrides = {"provider": "fake:scripted", "decider": "fake", "runs_dir": str(runs_dir), "stt": "fake:"}
    codex_settings = None
    if args.planner == "codex-stub":
        exe, codex_settings = make_codex_stub(scratch / "codex-stub")
        overrides.update(provider="chatgpt:", codex_bin=str(exe), data_dir=str(scratch / "codex-stub" / "data"))
    cfg = load_config(None, overrides)
    cfg.log_sessions = True
    hub = Hub(cfg)
    names = [args.scenario] if args.scenario != "all" else list(SCENARIOS)
    out: dict = {}
    async with serve(hub.websocket, "127.0.0.1", args.port, max_size=8 << 20, origins=[None]):
        for name in names:
            sc = SCENARIOS[name]
            pcm_clean = load_pcm(name)
            speech_end_s = last_voiced_s(pcm_clean)
            script = scratch / f"speed-script-{args.label}-{name}.txt"
            script.write_text(sc.script)
            if codex_settings is not None:
                turns = [[ln for ln in t.splitlines() if ln.strip()] for t in sc.script.split("---")]
                codex_settings.write_text(
                    json.dumps(
                        {"CODEX_STUB_LINES": json.dumps(turns), "BENCH_CODEX_START_MS": str(args.codex_start_ms)}
                    )
                )
            runs = []
            for i in range(1, args.runs + 1):
                jitter = lambda: rng.uniform(1 - args.jitter, 1 + args.jitter)  # noqa: E731
                stt_holder["stt"] = BenchSTT(sc.transcript, args.stt_ms * jitter() / 1000)
                os.environ.update(
                    FREEFALL_FAKE_SCRIPT_FILE=str(script),
                    FREEFALL_FAKE_TTFT_MS=str(args.ttft_ms * jitter()),
                    FREEFALL_FAKE_CHUNK_MS="10",
                    FREEFALL_FAKE_DECIDE_MS=str(args.decide_ms),
                    FREEFALL_FAKE_ANSWERS=json.dumps({"step_done": 0.95, "risk": 0, "needs_replan": 0.05}),
                )
                pcm = mix_noise(pcm_clean, rng)
                before = set(runs_dir.glob("*.jsonl")) if runs_dir.exists() else set()
                MODEL_FRAMES.update(planner=0, decider=0)
                r = await one_run(args.port, sc, pcm, speech_end_s, args, rng)
                await asyncio.sleep(0.2)  # let the session close its log
                r["planner_frames"], r["decider_frames"] = MODEL_FRAMES["planner"], MODEL_FRAMES["decider"]
                r["model_frames"] = r["planner_frames"] + r["decider_frames"]
                if codex_settings is not None:
                    from freefall.providers import chatgpt

                    await chatgpt.close_all()  # every run starts like a fresh app launch
                events = []
                for p in sorted(set(runs_dir.glob("*.jsonl")) - before):
                    events += [json.loads(x) for x in p.read_text().splitlines() if x.strip()]
                r["planner_turns"] = sum(1 for e in events if e.get("type") == "turn_done")
                r["replans_skipped"] = sum(1 for e in events if e.get("type") == "replan_skipped")
                r["run"] = i
                runs.append(r)
                print(
                    f"{name} {i}: {'ok' if r['ok'] else 'FAIL'} state={r['state']} endpoint={r['endpoint_ms']} "
                    f"feedback={r['feedback_ms']} action={r['action_ms']} answer={r['answer_ms']} "
                    f"done={r['done_ms']} turns={r['planner_turns']} frames={r['model_frames']}",
                    flush=True,
                )
            out[name] = runs
    return out


async def main_async(args) -> dict:
    undo = count_model_frames()
    try:
        return await _run_all(args)
    finally:
        undo()  # tests run in the same process: leave the classes as they were


COLUMNS = (
    ("endpoint", "endpoint_ms"),
    ("feedback", "feedback_ms"),
    ("pointer", "pointer_ms"),
    ("action", "action_ms"),
    ("answer", "answer_ms"),
    ("done", "done_ms"),
)


def table(results: dict) -> str:
    """p50 / p95 in ms from the end of speech; '-' where the scenario has no such event."""
    head = (
        "| scenario | "
        + " | ".join(f"{c} p50 / p95" for c, _ in COLUMNS)
        + " | planner calls | frames to model | success |"
    )
    rows = [head, "|---|" + "---:|" * (len(COLUMNS) + 3)]
    for name, runs in results.items():
        cells = []
        for _, key in COLUMNS:
            xs = [r[key] for r in runs if r[key] is not None]
            m, p = pct(xs, 0.5), pct(xs, 0.95)
            cells.append("-" if m is None else f"{m:.0f} / {p:.0f}")
        turns = sum(r["planner_turns"] for r in runs) / max(1, len(runs))
        # Runs recorded before frames were counted show "-", not 0.
        counted = [r["model_frames"] for r in runs if "model_frames" in r]
        frames = "-" if not counted else f"{sum(counted) / len(counted):.1f}"
        ok = sum(1 for r in runs if r["ok"])
        rows.append(f"| {name} | " + " | ".join(cells) + f" | {turns:.1f} | {frames} | {ok}/{len(runs)} |")
    return "\n".join(rows)


def machine() -> str:
    chip = ""
    if sys.platform == "darwin":
        try:
            chip = subprocess.run(
                ["sysctl", "-n", "machdep.cpu.brand_string"], capture_output=True, text=True, timeout=5
            ).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            chip = ""
    return f"{chip or platform.processor() or platform.machine()}, {platform.system()} {platform.release()}, Python {platform.python_version()}"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--runs", type=int, default=30)
    ap.add_argument("--scenario", choices=["all", *SCENARIOS], default="all")
    ap.add_argument("--label", default="speed")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--port", type=int, default=8793)
    ap.add_argument("--endpoint", default="vad", help="vad (energy endpoint) or release:MS (push to talk)")
    ap.add_argument("--stt-ms", type=float, default=300, help="simulated speech-to-text time for one request")
    ap.add_argument("--ttft-ms", type=float, default=1200, help="simulated model time to first token")
    ap.add_argument("--decide-ms", type=float, default=400, help="simulated decision latency")
    ap.add_argument("--jitter", type=float, default=0.15, help="+/- fraction applied to the stt and ttft times")
    ap.add_argument("--exec-ms", type=float, default=20, help="simulated client execution per command")
    ap.add_argument("--render-ms", type=float, default=150, help="simulated app reaction + capture delay")
    ap.add_argument("--ax-ms", type=float, default=100, help="simulated AX table read after each frame")
    ap.add_argument("--timeout", type=float, default=30)
    ap.add_argument(
        "--busy-screen",
        action="store_true",
        help="an animated banner changes a large part of the screen every --busy-ms; it is not in the AX table",
    )
    ap.add_argument("--busy-ms", type=float, default=250, help="banner frame interval with --busy-screen")
    ap.add_argument("--scratch", default=str(ROOT / ".scratch" / "perf"))
    ap.add_argument(
        "--planner",
        choices=["fake", "codex-stub"],
        default="fake",
        help="fake: fake:scripted with --ttft-ms; codex-stub: the chatgpt: provider on tests/codex_stub.py, "
        "a fresh app-server every run that takes --codex-start-ms to start",
    )
    ap.add_argument("--codex-start-ms", type=float, default=1500, help="injected app-server start-up (codex-stub)")
    ap.add_argument(
        "--replay",
        action="store_true",
        help="end of speech only: replay every fixture (plus a fan and a cough) through the energy endpoint",
    )
    args = ap.parse_args()
    if not args.endpoint == "vad" and not args.endpoint.startswith("release:"):
        ap.error("--endpoint is vad or release:MS")
    import freefall

    print(f"brain from {Path(freefall.__file__).parent}")
    Path(args.scratch).mkdir(parents=True, exist_ok=True)
    saved = {k: v for k, v in vars(args).items() if k != "scratch"}  # no local paths in shared results
    if args.replay:
        results = replay(args)
        out = Path(args.scratch) / f"endpoint-result-{args.label}.json"
        out.write_text(
            json.dumps(
                {"args": saved, "machine": machine(), "date": time.strftime("%Y-%m-%d"), "results": results}, indent=1
            )
        )
        print(
            f"\n{args.label}: end-of-speech replay, {args.runs} runs per audio, seed {args.seed}\n"
            f"machine: {machine()}\ndate: {time.strftime('%Y-%m-%d')}\nms from the last voiced 20 ms of the speech"
        )
        print(replay_table(results))
        return 0
    results = asyncio.run(main_async(args))
    summary = (
        f"{args.label}: {args.runs} runs per scenario, seed {args.seed}, endpoint {args.endpoint}, "
        + (
            f"planner codex-stub (app-server start {args.codex_start_ms:.0f} ms, fresh each run), "
            if args.planner == "codex-stub"
            else f"ttft {args.ttft_ms:.0f} ms, "
        )
        + f"stt {args.stt_ms:.0f} ms, decision {args.decide_ms:.0f} ms, "
        + (f"busy screen every {args.busy_ms:.0f} ms, " if args.busy_screen else "")
        + f"jitter {args.jitter:.2f}\nmachine: {machine()}\ndate: {time.strftime('%Y-%m-%d')}\n"
        "ms from the end of speech"
    )
    out = Path(args.scratch) / f"speed-result-{args.label}.json"
    out.write_text(
        json.dumps(
            {"args": saved, "machine": machine(), "date": time.strftime("%Y-%m-%d"), "results": results}, indent=1
        )
    )
    print("\n" + summary)
    print(table(results))
    return 0


if __name__ == "__main__":
    sys.exit(main())
