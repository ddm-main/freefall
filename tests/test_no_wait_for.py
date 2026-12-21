"""Nothing in the brain calls asyncio.wait_for. On Python 3.11 (supported,
see requires-python) wait_for drops a cancel that lands in the same loop step
as the awaited result. A planner turn the brain cancelled (an early done) then
carries on, and the brain waits forever for it. Code uses asyncio.timeout
around the await instead. CI runs a newer Python, where wait_for no longer
drops it, so this check stands in for a 3.11 run."""

from __future__ import annotations

import ast
from pathlib import Path

import freefall

SRC = Path(freefall.__file__).resolve().parent
# Files (relative to the package) allowed to keep a wait_for on purpose, with
# why. Keep it empty: a new entry needs a reason it can never be cancelled.
ALLOWED: dict[str, str] = {}


def wait_for_calls(path: Path) -> list[int]:
    """Lines that call asyncio's wait_for, under any name: asyncio.wait_for,
    an alias (import asyncio as aio), asyncio.tasks.wait_for, or
    from asyncio import wait_for (as anything)."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    modules = {"asyncio"}  # names bound to the asyncio module
    funcs: set[str] = set()  # names bound to wait_for itself
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.name == "asyncio" or a.name.startswith("asyncio."):
                    modules.add(a.asname or "asyncio")
        elif isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] == "asyncio":
            for a in node.names:
                if a.name == "wait_for":
                    funcs.add(a.asname or a.name)
                elif a.name == "tasks":
                    modules.add(a.asname or a.name)

    def is_module(e: ast.expr) -> bool:
        if isinstance(e, ast.Name):
            return e.id in modules
        # asyncio.tasks, aio.tasks
        return isinstance(e, ast.Attribute) and e.attr == "tasks" and is_module(e.value)

    lines = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        f = node.func
        if (isinstance(f, ast.Attribute) and f.attr == "wait_for" and is_module(f.value)) or (
            isinstance(f, ast.Name) and f.id in funcs
        ):
            lines.append(node.lineno)
    return sorted(lines)


def test_nothing_in_src_calls_asyncio_wait_for():
    files = sorted(SRC.rglob("*.py"))
    assert len(files) >= 80, f"scanned only {len(files)} files under {SRC}"
    found = {}
    for p in files:
        rel = p.relative_to(SRC).as_posix()
        if rel not in ALLOWED and (n := wait_for_calls(p)):
            found[rel] = n
    assert found == {}, f"use asyncio.timeout around the await instead: {found}"


def test_the_check_sees_every_spelling(tmp_path):
    cases = {
        "import asyncio\nasync def f(q):\n    return await asyncio.wait_for(q.get(), 1)\n": [3],
        "import asyncio as aio\nasync def f(q):\n    return await aio.wait_for(q.get(), 1)\n": [3],
        "import asyncio\nasync def f(q):\n    return await asyncio.tasks.wait_for(q.get(), 1)\n": [3],
        "import asyncio.tasks\nasync def f(q):\n    return await asyncio.tasks.wait_for(q.get(), 1)\n": [3],
        "from asyncio import wait_for\nasync def f(q):\n    return await wait_for(q.get(), 1)\n": [3],
        "from asyncio import wait_for as wf\nasync def f(q):\n    return await wf(q.get(), 1)\n": [3],
        "from asyncio import tasks\nasync def f(q):\n    return await tasks.wait_for(q.get(), 1)\n": [3],
        # Not asyncio's: a method of our own named wait_for.
        "async def f(ring):\n    return await ring.wait_for(lambda f: True, 1)\n": [],
    }
    for i, (code, want) in enumerate(cases.items()):
        p = tmp_path / f"c{i}.py"
        p.write_text(code)
        assert wait_for_calls(p) == want, code
