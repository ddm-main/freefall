"""A rejected or interrupted note must not reach task history or the client."""

import asyncio
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock

import pytest

from freefall.config import Config
from freefall.server.session import Session
from freefall.types import Frame


def app_fields(mcp):
    """An MCP task record (or list) as the app sees it: MCP adds `outcome`
    (public #1164), task.updated does not."""
    if isinstance(mcp, list):
        return [app_fields(t) for t in mcp]
    return {k: v for k, v in mcp.items() if k != "outcome"}


@asynccontextmanager
async def session():
    s = Session(Config(provider="fake", decider="fake"), ws=object())
    s.emit = AsyncMock()
    s.ring.push(Frame(b"\xff\xd8jpeg", 64, 40, s.clock.now()))
    try:
        yield s
    finally:
        await s.close()


def updates(s):
    return [call.kwargs for call in s.emit.await_args_list if call.args == ("task.updated",)]


@pytest.mark.parametrize(
    "reply, status",
    [({"ok": True}, "ok"), ({"ok": False, "error": "refused"}, "error: refused"), (None, "error: no acknowledgement")],
)
def test_note_waits_for_acknowledgement(reply, status):
    async def run():
        async with session() as s:
            task = s.tasks.add("first")
            s.tasks.note("existing")
            before = []

            async def request(*args, **kwargs):
                before.append((s.tasks.notes(task.id), updates(s)))
                return reply

            s.request = request
            result = await s.call("act", lines=['note "blue"'])
            assert result == [f'note "blue" ({status})']
            saved = app_fields(await s.call("task_status", id=task.id))
            assert saved["notes"] == (["existing", "blue"] if status == "ok" else ["existing"])
            assert updates(s) == ([saved] if status == "ok" else [])
            assert before == [(["existing"], [])]

    asyncio.run(run())


@pytest.mark.parametrize("active", [True, False])
def test_note_keeps_the_original_target_while_waiting(active):
    async def run():
        async with session() as s:
            first = s.tasks.add("first") if active else None

            async def request(*args, **kwargs):
                s.tasks.add("second", activate=True)
                return {"ok": True}

            s.request = request
            assert await s.call("act", lines=['note "blue"']) == ['note "blue" (ok)']
            assert s.tasks.notes() == ["blue"]
            assert s.tasks.notes(s.tasks.active().id) == []
            if first:
                assert s.tasks.notes(first.id) == ["blue"]
            assert updates(s) == app_fields(await s.call("tasks"))

    asyncio.run(run())


def test_stop_while_a_note_is_pending():
    async def run():
        pending = asyncio.Event()

        async def request(*args, **kwargs):
            pending.set()
            await asyncio.Future()

        async with session() as s:
            s.request = request
            s.tasks.add("first")
            async with asyncio.timeout(3):
                job = asyncio.create_task(s.call("act", lines=['note "blue"']))
                await pending.wait()
                await s.call("stop")
                with pytest.raises(ValueError, match="interrupted"):
                    await job
            assert s.tasks.notes() == []
            assert all(update["notes"] == [] for update in updates(s))

    asyncio.run(run())
