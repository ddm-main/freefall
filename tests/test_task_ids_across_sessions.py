"""MCP status polling across an app reconnect (public #1039) and a brain
process restart (public #1159).

`freefall_run_task` returns a task id and the caller polls
`freefall_task_status` with it. Task ids used to start again at 1 in every app
session, so after the app reconnected, an old id could answer for a newer task
of the new session, even one with the same title. Ids are now unique for the
life of the brain (one counter in the Hub shared by every session), and an id
from an earlier session is an unknown task, never another one.

Across a brain process restart the counter also used to start at 1 again, so
an MCP client that stayed alive while the brain restarted could get a newer
task for an old id. Each brain process now starts its ids in its own numeric
block, so an old id is still unknown after the restart.

Offline, after the reporter's check: one Hub, real WebSocket sessions one
after the other, the MCP control path (Hub.control, what the MCP bridge
calls), tasks seeded directly. No capture, input or model.
"""

import asyncio
import json
from contextlib import asynccontextmanager

from test_server import send, until
from ws_test_server import APP_OWNER_TOKEN, owner_fields, socket_dir, ws_connection

from freefall.config import Config
from freefall.server import Hub
from freefall.tasks import TaskStore


class _Writer:
    def __init__(self):
        self.out = b""

    def write(self, data):
        self.out += data

    async def drain(self):
        pass

    def close(self):
        pass


async def control(hub, **req):
    """One MCP control request, as the bridge sends it over the brain's socket."""
    reader = asyncio.StreamReader()
    reader.feed_data(json.dumps(req).encode() + b"\n")
    reader.feed_eof()
    w = _Writer()
    await hub.control(reader, w)
    return json.loads(w.out)


@asynccontextmanager
async def app_session(hub, tmp, name):
    """The app connected: one session for as long as the block runs."""
    before = set(hub.sessions)
    async with ws_connection(hub.websocket, f"{tmp}/{name}") as ws:
        await send(ws, "session.create", mode="dry-run", modes=["dry-run"], **owner_fields())
        await until(ws, "session.created", brain="freefall/0.2")
        (s,) = set(hub.sessions) - before
        yield ws, s
    for _ in range(100):  # the brain drops the session when the socket closes
        if s not in hub.sessions:
            break
        await asyncio.sleep(0.01)
    assert s not in hub.sessions


def hub():
    return Hub(Config(provider="fake", decider="fake", stt="fake:search"), owner_token=APP_OWNER_TOKEN)


def test_an_id_from_before_a_reconnect_never_answers_for_a_newer_task():
    async def run():
        h = hub()
        with socket_dir() as tmp:
            async with app_session(h, tmp, "a") as (_, a):
                first = a.tasks.add("Open the report", activate=True)
                a.stopped.add(first.id)
                status = await control(h, op="task_status", id=first.id)
                assert status["value"]["state"] == "stopped"
                assert status["value"]["task_id"] == first.id
            # The app reconnects: a new session, nothing started yet.
            async with app_session(h, tmp, "b") as (_, b):
                gone = await control(h, op="task_status", id=first.id)
                assert gone == {"error": "unknown task: not started in this app session"}
                # Its first task, with the same title, gets a new id.
                second = b.tasks.add("Open the report", activate=True)
                assert second.id != first.id
                b.tasks.done(second.id)
                assert await control(h, op="task_status", id=first.id) == gone, "never the newer task"
                # Polling the new task in its own session works as before.
                mine = await control(h, op="task_status", id=second.id)
                assert mine["value"]["state"] == "done" and mine["value"]["task_id"] == second.id
                listed = await control(h, op="tasks")
                assert [t["task_id"] for t in listed["value"]] == [second.id]

    asyncio.run(run())


def test_ids_keep_counting_across_many_reconnects():
    async def run():
        h = hub()
        seen = []
        with socket_dir() as tmp:
            for n in range(4):
                async with app_session(h, tmp, f"s{n}") as (_, s):
                    seen += [s.tasks.add(f"task {n}.{k}").id for k in range(3)]
        assert seen == sorted(seen) and len(set(seen)) == len(seen) == 12

    asyncio.run(run())


def test_two_connected_apps_are_still_refused():
    async def run():
        h = hub()
        with socket_dir() as tmp:
            async with app_session(h, tmp, "a") as (_, a), app_session(h, tmp, "b") as (_, b):
                ta, tb = a.tasks.add("Open the report"), b.tasks.add("Open the report")
                assert ta.id != tb.id, "ids are unique while both are connected too"
                assert await control(h, op="task_status", id=ta.id) == {"error": "connect only one app for MCP control"}
            assert await control(h, op="task_status", id=ta.id) == {"offline": True}

    asyncio.run(run())


def test_an_id_from_before_a_brain_restart_never_answers_for_a_newer_task():
    async def run():
        with socket_dir() as tmp:
            # First brain process: client A starts and stops a task.
            old = hub()
            async with app_session(old, tmp, "a") as (_, a):
                first = a.tasks.add("Open the report", activate=True)
                a.stopped.add(first.id)
                status = await control(old, op="task_status", id=first.id)
                assert status["value"]["state"] == "stopped"
                assert status["value"]["task_id"] == first.id
            # The brain exits and a new process starts on the same control path.
            fresh = hub()
            async with app_session(fresh, tmp, "a") as (_, b):
                # Client B's first task, with the same title, gets a new id.
                second = b.tasks.add("Open the report", activate=True)
                assert second.id != first.id
                b.tasks.done(second.id)
                # Client A never saw the offline interval; its old id must not
                # answer for B's finished task.
                gone = await control(fresh, op="task_status", id=first.id)
                assert gone == {"error": "unknown task: not started in this app session"}
                mine = await control(fresh, op="task_status", id=second.id)
                assert mine["value"]["state"] == "done" and mine["value"]["task_id"] == second.id

    asyncio.run(run())


def test_hubs_get_numeric_json_safe_ids_from_separate_ranges():
    a, b = hub(), hub()
    ids_a = [a.task_ids() for _ in range(3)]
    ids_b = [b.task_ids() for _ in range(3)]
    assert all(isinstance(i, int) and 0 < i < 2**53 for i in ids_a + ids_b)
    assert ids_a == sorted(ids_a) and ids_b == sorted(ids_b)
    assert set(ids_a).isdisjoint(ids_b)


def test_a_store_without_the_brain_counter_still_counts_from_one(tmp_path):
    # The CLI's own task file and the MCP bridge's local session: unchanged.
    store = TaskStore()
    assert [store.add(t).id for t in ("a", "b")] == [1, 2]
    disk = TaskStore(tmp_path / "tasks.sqlite")
    assert disk.add("a").id == 1
    disk.close()
    again = TaskStore(tmp_path / "tasks.sqlite")
    assert again.add("b").id == 2, "a file keeps counting where it stopped"
    again.close()
    ids = iter([41, 42])
    shared = TaskStore(next_id=lambda: next(ids))
    assert [shared.add("a").id, shared.add("b").id] == [41, 42]
    assert shared.get(41).title == "a" and shared.get(1) is None
