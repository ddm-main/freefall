"""A planned task that ends without `done` says why, in the overlay, in
History and in brain.log (#96)."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from freefall.brain import RunResult
from freefall.config import Config
from freefall.server.session import Session, failure_message


def finish(result=None, raises=None, monkeypatch=None):
    async def run():
        session = Session(Config())
        session.emit = AsyncMock()
        task = session.tasks.add("open my mail", activate=True)
        session.current = task.id

        async def fake_run(_):
            if raises:
                raise raises
            return result

        try:
            await session.plan(SimpleNamespace(run=fake_run, cfg=SimpleNamespace(guide=False), said=[]), task)
            errors = [c.kwargs for c in session.emit.await_args_list if c.args == ("error",)]
            return errors, session.tasks.notes(task.id), session.describe(session.tasks.get(task.id))["state"]
        finally:
            await session.close()

    return asyncio.run(run())


def test_model_error_reaches_the_user_history_and_log(monkeypatch, capsys):
    fake_key = "-".join(["sk", "test", "0123456789abcdef"])  # joined at runtime: not a literal for secret scanners
    monkeypatch.setenv("OPENAI_API_KEY", fake_key)
    result = RunResult("error", error=f"HTTPStatusError: 401 Unauthorized for key {fake_key}")
    errors, notes, state = finish(result)
    message = "Task failed: HTTPStatusError: 401 Unauthorized for key [redacted]"
    assert errors == [{"code": "error", "message": message}]
    assert notes == [message]
    assert state == "stopped"
    err = capsys.readouterr().err
    assert "401 Unauthorized" in err and fake_key not in err


@pytest.mark.parametrize(
    "result, message",
    [
        (RunResult("max_turns", turns=6), "Stopped after 6 turns without finishing"),
        (RunResult("timeout"), "Task exceeded its time limit"),
        (RunResult("max_turns", turns=1), "Stopped after 1 turn without finishing"),
        (
            RunResult("stuck", error="the same actions ran 3 turns in a row without finishing: click 746 519"),
            "Stopped: the same actions kept repeating without progress",
        ),
        (
            RunResult("unverified", summary="opened Mail", error="model said done but step_done p=0.20 < 0.5"),
            "Task ended without verification: model said done but step_done p=0.20 < 0.5",
        ),
    ],
)
def test_each_status_has_its_own_message(result, message):
    errors, notes, _ = finish(result)
    assert errors == [{"code": result.status, "message": message}]
    # An unverified run keeps the model's claim in History, marked as unverified.
    assert notes == (["Not verified: opened Mail"] if result.status == "unverified" else [message])


def test_unexpected_exception_is_named_not_hidden(capsys):
    errors, notes, state = finish(raises=ValueError("frame ring closed"))
    assert errors == [{"code": "task", "message": "Task failed: ValueError: frame ring closed"}]
    assert notes == ["Task failed: ValueError: frame ring closed"]
    assert state == "stopped"
    assert "frame ring closed" in capsys.readouterr().err


def test_done_is_not_an_error():
    errors, notes, _ = finish(RunResult("done", summary="opened Mail"))
    assert errors == [] and notes == ["opened Mail"]


FAKE_PASS = "-".join(["synthetic", "proxy", "pass"])  # built at runtime, not a literal credential


@pytest.mark.parametrize("sep", ["/", "@", "/c@x:"])
def test_planner_proxy_error_hides_the_password(monkeypatch, capsys, sep):
    # --provider openai-realtime behind a SOCKS proxy: a malformed proxy URL
    # comes back in the task error and must not reach the client, History or
    # brain.log, even where the error quotes the password outside the URL.
    from urllib.parse import quote

    password = "ab" + sep + FAKE_PASS
    monkeypatch.setenv("SOCKS_PROXY", "socks5h://user:" + quote(password, safe="") + "@127.0.0.1:9")
    error = f"InvalidProxy: socks5h://user:{password}@127.0.0.1:9 (password {password} rejected)"
    errors, notes, _ = finish(RunResult("error", error=error))
    shown = errors[0]["message"]
    assert shown.startswith("Task failed: InvalidProxy: socks5h://[redacted]@127.0.0.1:9")
    for text in (shown, notes[0], capsys.readouterr().err):
        assert FAKE_PASS not in text, text


def test_message_is_bounded():
    assert len(failure_message(RunResult("error", error="x" * 2000))) == 300


def test_model_failure_names_the_model_not_verification(capsys):
    # A provider error (bad key, rate limit, network, unreadable reply) says
    # the model call failed and why; never "without verification".
    result = RunResult("error", error="HTTP 429 from api.openai.com: Rate limit reached (rate_limit_exceeded)")
    result.failed_model = "openai:gpt-6-luna"
    errors, notes, state = finish(result)
    message = (
        "Model call failed (openai:gpt-6-luna): HTTP 429 from api.openai.com: Rate limit reached (rate_limit_exceeded)"
    )
    assert errors == [{"code": "error", "message": message}]
    assert notes == [message] and state == "stopped"
    assert f"error: {message}" in capsys.readouterr().err


def test_multiline_error_is_one_line():
    message = failure_message(RunResult("error", error="HTTP 500\n<html>\n  oops"))
    assert message == "Task failed: HTTP 500 <html> oops"


@pytest.mark.parametrize("line", ['type "private note"', 'type #3 "private note"', 'type "truncated'])
def test_stuck_never_repeats_typed_text(line, capsys):
    # The repeat guard quotes the repeated lines; typed text stays out of the
    # overlay, History and brain.log (from public #276 by 5aranx).
    result = RunResult("stuck", summary=line, error=f"skipped a third attempt at the same actions: click 10 10; {line}")
    errors, notes, _ = finish(result)
    for text in (errors[0]["message"], notes[0], capsys.readouterr().err):
        assert "private note" not in text and "truncated" not in text


def test_timeout_is_logged(capsys):
    errors, notes, _ = finish(raises=TimeoutError())
    assert errors == [{"code": "timeout", "message": "Task exceeded its time limit"}]
    assert "timeout: Task exceeded its time limit" in capsys.readouterr().err
