from codecs import BOM_UTF8

import pytest

from freefall.cli import main
from freefall.telemetry import read_run


def test_replay_accepts_powershell_utf8_without_changing_event_text(tmp_path, capsys):
    path = tmp_path / "resaved.jsonl"
    log = (
        '{"type":"session","provider":"fake:demo"}\r\n{"type":"run_done","t":1,"status":"done","summary":"café\ufeff!"}'
    )
    for prefix in (b"", BOM_UTF8):
        path.write_bytes(prefix + log.encode())
        assert read_run(path)[1]["summary"] == "café\ufeff!"
        assert main(["replay", str(path)]) == 0
        captured = capsys.readouterr()
        assert "done: café\ufeff!" in captured.out
        assert not captured.err


@pytest.mark.parametrize("prefix, line", [(BOM_UTF8, 1), (b" ", 1), (b"\n", 2)])
def test_replay_rejects_a_bom_anywhere_but_byte_zero(tmp_path, capsys, prefix, line):
    path = tmp_path / "invalid.jsonl"
    path.write_bytes(prefix + BOM_UTF8 + b'{"type":"session"}\n')
    assert main(["replay", str(path)]) == 1
    assert f"line {line}: invalid JSON record" in capsys.readouterr().err


def test_replay_bom_before_blank_line_preserves_partial_tail_diagnostic(tmp_path, capsys):
    path = tmp_path / "partial.jsonl"
    path.write_bytes(BOM_UTF8 + b'\r\n{"type":"session","provider":"fake:demo"}\r\n{"type":"\xe2\x82')
    assert main(["replay", str(path)]) == 1
    captured = capsys.readouterr()
    assert "provider=fake:demo" in captured.out
    assert "line 3: invalid UTF-8" in captured.err and "showing complete records only" in captured.err
