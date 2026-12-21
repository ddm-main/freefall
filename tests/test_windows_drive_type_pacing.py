"""Windows Drive typing keeps its 15 ms pause at every length; the brain
refuses a Windows Drive `type` line over 1,000 characters up front and tells
the model to split it (public #939, #1129). Unit tests only: no Windows
machine and no real-app run."""

import asyncio
import re
from pathlib import Path

import pytest

from freefall.commands import MAX_TYPE_CHARS, Command, parse_line
from freefall.config import Config
from freefall.providers.fake import FakeProvider
from freefall.server.dispatch import WINDOWS_DRIVE_TYPE_CHARS, type_too_long
from freefall.server.session import Session
from freefall.types import Frame

from brain_host import as_brain_host

ROOT = Path(__file__).resolve().parents[1]
KEYS_RS = ROOT / "clients/windows/src/keys.rs"


def _type(n: int) -> Command:
    cmd = parse_line(f'type "{"a" * n}"', width=80, height=60)
    assert isinstance(cmd, Command) and cmd.verb == "type"
    return cmd


def test_the_cap_is_1000_characters_and_fits_the_30_s_wait_at_15_ms():
    src = KEYS_RS.read_text(encoding="utf-8")
    gap = re.search(r"pub const TYPE_GAP_MS:\s*u64\s*=\s*(\d+);", src)
    assert gap is not None and int(gap.group(1)) == 15
    assert "TYPE_BUDGET_MS" not in src and "fn type_gap_ms" not in src, "the pause never shrinks"
    assert WINDOWS_DRIVE_TYPE_CHARS == 1_000 < MAX_TYPE_CHARS
    # 999 pauses of 15 ms: about 15 s, well inside the brain's 30 s wait.
    assert (WINDOWS_DRIVE_TYPE_CHARS - 1) * int(gap.group(1)) < 30_000 / 2 + 1


def test_1000_characters_pass_and_1001_are_refused():
    assert type_too_long(_type(1_000), "drive", "windows") is None
    why = type_too_long(_type(1_001), "drive", "windows")
    assert why is not None
    assert "1001 characters refused" in why
    assert "at most 1000 characters in one type line" in why
    assert "Nothing was typed" in why
    assert "Split the text into type lines of at most 1000 characters each" in why
    assert type_too_long(_type(MAX_TYPE_CHARS), "drive", "windows") is not None


def test_only_windows_drive_type_lines_are_capped():
    long = _type(MAX_TYPE_CHARS)
    for mode in ("dry-run", "guide", "background"):
        assert type_too_long(long, mode, "windows") is None
    for platform in ("macos", "linux"):
        assert type_too_long(long, "drive", platform) is None
    el_type = Command("el_type", {"el": 1, "text": "a" * MAX_TYPE_CHARS}, "", 0)
    assert type_too_long(el_type, "drive", "windows") is None
    assert type_too_long(Command("click", {"x": 1, "y": 1}, "click 1 1", 0), "drive", "windows") is None


def test_the_brain_platform_default_counts(monkeypatch):
    from freefall import platforms

    monkeypatch.setattr(platforms, "local_platform", lambda: "windows")
    assert type_too_long(_type(1_001), "drive", None) is not None
    monkeypatch.setattr(platforms, "local_platform", lambda: "macos")
    assert type_too_long(_type(1_001), "drive", None) is None


def _session(monkeypatch, platform="windows", mode="drive"):
    as_brain_host(monkeypatch, platform)
    s = Session(Config(provider="fake", decider="fake"))
    s.local = False
    s.platform = platform
    s.mode, s.consent, s.modes = mode, True, {"dry-run", "background", "drive"}
    s.ring.push(Frame(b"test", 80, 60, 0))
    return s


def _run(s, script, task="fill the form"):
    sent = []

    async def emit(kind, **data):
        pass

    async def request(key, kind, timeout, *, cmds):
        if not cmds[0]["line"].startswith(("done", "say")):
            sent.append(cmds[0]["line"])
        return {"ok": True}

    async def go():
        s.emit, s.request = emit, request
        try:
            brain = s.brain(model=FakeProvider(script=script))
            result = await brain.run(task)
            return result, brain
        finally:
            await s.close()

    result, brain = asyncio.run(go())
    return result, brain, sent


def test_a_1001_character_line_never_reaches_the_client_and_the_model_splits_it(monkeypatch):
    over, half = "a" * 1_001, "a" * 500
    script = [
        f'type "{over}"\npress return\n',
        f'type "{half}"\ntype "{half}a"\ndone "typed"\n',
    ]
    result, brain, sent = _run(_session(monkeypatch), script)
    # The long line and the Return after it were never sent; the split lines were.
    assert sent == [f'type "{half}"', f'type "{half}a"']
    assert result.status == "done" and not brain.killswitch.stopped
    told = brain.provider.calls[1]["messages"][1].content
    assert "type of 1001 characters refused" in told
    assert "Split the text into type lines of at most 1000 characters each" in told
    assert any("refused: too long for Windows Drive" in c for c in brain.confirmed)
    assert not any(over in c for c in brain.confirmed), "the refusal does not echo the whole text"


def test_a_1000_character_line_is_sent_whole(monkeypatch):
    line = "a" * 1_000
    result, brain, sent = _run(_session(monkeypatch), [f'type "{line}"\ndone "typed"\n'])
    assert sent == [f'type "{line}"']
    assert result.status == "done"
    assert not any("refused" in c for c in brain.confirmed)


@pytest.mark.parametrize("platform, mode", [("macos", "drive"), ("linux", "drive"), ("windows", "background")])
def test_other_platforms_and_modes_send_the_long_line(monkeypatch, platform, mode):
    line = "a" * 1_001
    s = _session(monkeypatch, platform, mode)
    s.target_app = "Notepad" if mode == "background" else None
    result, brain, sent = _run(s, [f'type "{line}"\ndone "typed"\n'])
    assert sent == [f'type "{line}"']


def test_the_task_stops_when_the_model_keeps_sending_long_lines(monkeypatch):
    over = f'type "{"a" * 1_001}"\n'
    result, brain, sent = _run(_session(monkeypatch), [over] * 6, task="paste the essay")
    assert sent == []
    assert brain.killswitch.stopped and result.status == "stopped"


def test_live_and_mcp_act_refuse_the_line_before_it_gets_a_command_id(monkeypatch):
    async def go():
        s = _session(monkeypatch)
        sent = []

        async def emit(kind, **data):
            pass

        async def request(key, kind, timeout, *, cmds):
            sent.append(cmds[0]["line"])
            return {"ok": True}

        s.emit, s.request = emit, request
        try:
            serial = s.serial
            confirmed = await s.brain().raw([f'type "{"a" * 1_001}"', "press return"])
            return sent, confirmed, s.serial - serial
        finally:
            await s.close()

    sent, confirmed, ids = asyncio.run(go())
    assert sent == [] and ids == 0
    assert confirmed == ["type (1001 characters) (refused: too long for Windows Drive)"]
