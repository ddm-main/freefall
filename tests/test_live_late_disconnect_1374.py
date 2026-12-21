"""public #1374: a late Live disconnect reported an old error after a retry.

When the provider dropped Live, the old backend's close could finish after
the user had already started Live again on the same provider, and that
retry had stopped or been refused. `self.live is None` then looked like "no
replacement", and the old end went out as a second `live.state` off with
"live session closed". An end is reported only when no start came since.
Reported with an offline reproduction by jiangjiangshishi123.
"""

import asyncio
from unittest.mock import AsyncMock

import pytest
from test_live import local_session

from freefall.live.base import LiveEvent
from freefall.live.fake import FakeLiveBackend
from freefall.server.session import LiveStartError


def states(s):
    return [c.kwargs for c in s.emit.await_args_list if c.args[0] == "live.state"]


async def closing_old(s):
    """Start Live, let its provider drop it, and hold the old backend's close."""
    await s.live_start()
    old = s.live
    closing, release = asyncio.Event(), asyncio.Event()

    async def slow_close():
        closing.set()
        await release.wait()

    old.backend.close = slow_close
    await old.backend.q.put(LiveEvent("closed"))
    await asyncio.wait_for(closing.wait(), 2)
    return old, release


def test_without_a_retry_the_disconnect_is_still_reported():
    async def run():
        s, _ = local_session()
        s.emit = AsyncMock()
        old, release = await closing_old(s)
        release.set()
        await asyncio.wait_for(old.loops[0], 2)
        return states(s)

    out = asyncio.run(run())
    assert out[-1]["on"] is False and out[-1].get("error") == "live session closed"


def test_a_retry_that_stopped_normally_gets_no_old_error():
    async def run():
        s, _ = local_session()
        s.emit = AsyncMock()
        old, release = await closing_old(s)
        try:
            await s.live_start()  # same provider: fake:fixture
            await s.live_stop()  # the user turns it off normally
            before = len(states(s))
            release.set()
            await asyncio.wait_for(old.loops[0], 2)
            return states(s), before
        finally:
            release.set()
            await s.live_stop()

    out, before = asyncio.run(run())
    assert len(out) == before  # nothing after releasing the old backend
    assert out[-1] == {"on": False, "provider": "fake:fixture"}  # the retry's own normal off


def test_a_refused_retry_keeps_its_own_error_last(monkeypatch):
    async def run():
        s, _ = local_session()
        s.emit = AsyncMock()
        old, release = await closing_old(s)
        try:

            async def refuse(self, *a, **kw):
                raise RuntimeError("no Gemini API key")

            monkeypatch.setattr(FakeLiveBackend, "connect", refuse)
            with pytest.raises(LiveStartError):
                await s.live_start()
            before = len(states(s))
            release.set()
            await asyncio.wait_for(old.loops[0], 2)
            return states(s), before
        finally:
            release.set()
            await s.live_stop()

    out, before = asyncio.run(run())
    assert len(out) == before
    assert out[-1]["on"] is False and "no Gemini API key" in out[-1]["error"]
