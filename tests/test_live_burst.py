"""Live frame rate right after an act (public #71), on simulated time.

The fake backend counts the frames the Live agent sends while the client
pushes a changed screen four times a second: a burst after an act, the slow
rate at rest, and never a held frame. The resolver wakes on a changed frame.
"""

import asyncio
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from PIL import Image

from freefall.capture.ring import FrameRing
from freefall.live import Resolver
from freefall.live.agent import LiveAgent
from freefall.live.fake import FakeLiveBackend
from freefall.live.gemini import GeminiLiveBackend
from freefall.live.openai import OpenAIRealtimeBackend
from freefall.types import Frame

real_sleep = asyncio.sleep


def screen(i: int) -> bytes:
    buf = BytesIO()
    Image.new("RGB", (64, 40), "white" if i % 2 else "black").save(buf, "JPEG")
    return buf.getvalue()


class Done(Exception):
    pass


def run_frames(monkeypatch, *, act_t, until, held=()):
    """Run LiveAgent._frames on a simulated clock. The client pushes a changed
    frame every 0.25 s (its 4 fps cap). Returns the send times and frames."""
    now = [0.0]
    frames: list[Frame] = []

    async def sleep(d):
        now[0] += max(d, 1e-3)  # a tiny remainder must still move the clock (float absorption)
        await real_sleep(0)

    async def wait_for(pred, timeout=5):
        nxt = (int(now[0] / 0.25) + 1) * 0.25
        if nxt >= until:
            raise Done
        now[0] = nxt
        i = len(frames) + 1
        frames.append(Frame(screen(i), 64, 40, nxt, seq=i, meta={"held": i in held}))
        return frames[-1]

    session = Mock()
    session.clock.now = lambda: now[0]
    session.ring.wait_for = wait_for
    session.ring.newest = lambda: frames[-1] if frames else None
    session.frame_hold = lambda f: ("password field", 0.0) if f.meta.get("held") else None
    backend = FakeLiveBackend()
    sent: list[tuple[float, Frame]] = []

    async def send_frame(frame, note=""):
        backend.frames_sent += 1
        sent.append((now[0], frame))
        return True

    backend.send_frame = send_frame
    agent = LiveAgent(session, backend, None, None)
    agent.last_act_t = act_t
    agent.last_tool_t = act_t if act_t is not None else -1e9
    # Simulated time for the pacing loop only (built after the agent's queues and locks).
    monkeypatch.setattr("freefall.live.agent.asyncio", SimpleNamespace(sleep=sleep))
    monkeypatch.setattr("freefall.live.agent.time", SimpleNamespace(monotonic=lambda: now[0]))

    async def go():
        try:
            await agent._frames()
        except Done:
            pass

    asyncio.run(go())
    return sent, frames


def test_changed_frames_burst_for_two_seconds_after_an_act(monkeypatch):
    sent, _ = run_frames(monkeypatch, act_t=0.0, until=12.0)
    burst = [t for t, _ in sent if t < 2.0]
    assert len(burst) >= 4  # 2 to 3 fps on changed frames
    # Then back to the usual rate: 1 fps while the act is recent, 1 per 3 s at rest.
    after = [t for t, _ in sent if 2.5 <= t < 6.0]
    assert all(b - a >= 1.0 - 1e-9 for a, b in zip(after, after[1:]))
    rest = [t for t, _ in sent if t >= 7.0]
    assert rest and len(rest) <= (12.0 - 7.0) * 1  # at most 1 per second at rest
    assert all(b - a >= 1.0 - 1e-9 for a, b in zip(rest, rest[1:]))


def test_at_rest_no_burst(monkeypatch):
    sent, _ = run_frames(monkeypatch, act_t=None, until=10.0)
    assert 1 <= len(sent) <= 10  # at most 1 per second
    assert all(b - a >= 1.0 - 1e-9 for (a, _), (b, _) in zip(sent, sent[1:]))


def test_a_held_frame_is_never_sent_even_in_the_burst(monkeypatch):
    held = set(range(1, 9))  # every frame in the first two seconds is held
    sent, frames = run_frames(monkeypatch, act_t=0.0, until=4.0, held=held)
    assert frames and any(f.meta["held"] for f in frames)
    assert sent  # frames flow again once the hold is over
    assert not any(f.meta["held"] for _, f in sent)
    assert all(t > 2.0 for t, _ in sent)


def test_burst_rates_stay_within_each_api():
    assert GeminiLiveBackend.burst_fps <= GeminiLiveBackend.max_fps == 1.0  # Gemini's 1 fps cap
    assert 2.0 <= OpenAIRealtimeBackend.burst_fps <= 3.0
    assert 2.0 <= FakeLiveBackend.burst_fps <= 3.0
    agent = LiveAgent(Mock(), FakeLiveBackend(), None, None)
    agent.s.clock.now = lambda: 10.0
    agent.last_act_t = 9.0
    assert agent.frame_gap() == 1 / FakeLiveBackend.burst_fps
    agent.last_act_t = agent.last_tool_t = 7.5
    assert agent.frame_gap() == 1.0  # recent tool: the usual busy rate
    gemini = LiveAgent(agent.s, Mock(max_fps=1.0, burst_fps=1.0), None, None)
    gemini.last_act_t = 9.5
    assert gemini.frame_gap() == 1.0


def test_resolver_retries_when_a_changed_frame_arrives(monkeypatch):
    # A poll so long that only the frame can wake the retry in time.
    monkeypatch.setattr("freefall.live.resolve.AX_POLL_S", 30)
    target = {"role": "AXButton", "title": "Open", "x": 10, "y": 10, "w": 40, "h": 20}

    async def run():
        ring = FrameRing()
        ring.push(Frame(screen(1), 64, 40, 0.0))
        answers = [[], [], [target]]
        query = AsyncMock(side_effect=lambda: answers.pop(0))
        resolver = Resolver(query, None, ring.newest, ring=ring)

        async def waiting_for_a_frame():
            # Loop turns, not a wall-clock sleep: on Windows a 10 ms sleep can
            # end within one turn (the clock ticks every 15.6 ms), before the
            # resolver has run. A push takes the ring's waiters; the resolver
            # is back to waiting once it has registered again.
            for _ in range(10_000):
                if ring._waiters or lookup.done():
                    return
                await real_sleep(0)
            raise AssertionError("the resolver never went back to waiting for a frame")

        lookup = asyncio.create_task(resolver.find("Open button", wait_s=30))
        await waiting_for_a_frame()
        assert query.await_count == 1 and not lookup.done()
        ring.push(Frame(screen(1), 64, 40, 0.1, changed=False))  # a heartbeat: no retry
        await waiting_for_a_frame()
        assert query.await_count == 1 and not lookup.done()
        ring.push(Frame(screen(2), 64, 40, 0.2))  # the screen changed: look again now
        await waiting_for_a_frame()
        assert query.await_count == 2 and not lookup.done()
        ring.push(Frame(screen(3), 64, 40, 0.3))
        found = await asyncio.wait_for(lookup, 1)
        assert found is not None and found.via == "ax" and query.await_count == 3

    asyncio.run(run())
