"""Speech model commands report storage failures over the app's line protocol."""

import signal
import sys

import pytest

from freefall.audio import local_speech
from freefall.cli import main

SPEC = "whisper:small"


@pytest.fixture
def folder(monkeypatch, tmp_path):
    monkeypatch.setenv("FREEFALL_MODELS_DIR", str(tmp_path / "models"))
    monkeypatch.setattr(local_speech, "python_supported", lambda: True)
    monkeypatch.setattr(local_speech, "runtime_available", lambda: True)
    monkeypatch.setattr(signal, "signal", lambda *_: None)
    return local_speech.model_dir(SPEC)


def test_install_reports_unusable_model_folder(folder, capsys):
    folder.parent.write_bytes(b"occupied")
    assert main(["speech-model", "install", SPEC]) == 1
    out = capsys.readouterr().out
    assert out.startswith("error Cannot create") and "ready" not in out.splitlines()
    assert folder.parent.read_bytes() == b"occupied"


def test_install_reports_failed_partial_file_cleanup(folder, monkeypatch, capsys):
    folder.mkdir(parents=True)
    first = next(iter(local_speech.MODELS[SPEC].files))
    (folder / (first + ".part")).mkdir()
    monkeypatch.setattr(local_speech, "other_copies", lambda: [])
    monkeypatch.setattr(local_speech.httpx.Client, "stream", lambda *a, **kw: denied())
    assert main(["speech-model", "install", SPEC]) == 1
    assert capsys.readouterr().out.startswith("error Cannot save")


def denied():
    raise PermissionError("in use")


def test_remove_does_not_claim_success_if_files_remain(folder, monkeypatch, capsys):
    folder.mkdir(parents=True)
    (folder / "model.bin").write_bytes(b"model")
    monkeypatch.setattr(local_speech.os, "unlink", lambda *a, **kw: denied())
    assert main(["speech-model", "remove", SPEC]) == 1
    out = capsys.readouterr().out
    assert out.startswith("error Cannot remove") and "missing" not in out.splitlines()
    assert (folder / "model.bin").is_file()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows blocks removal of a file opened without delete sharing")
def test_locked_file_can_be_removed_after_the_reader_closes(folder, capsys):
    folder.mkdir(parents=True)
    model = folder / "model.bin"
    model.write_bytes(b"model")
    with model.open("rb"):
        assert main(["speech-model", "remove", SPEC]) == 1
        assert capsys.readouterr().out.startswith("error Cannot remove")
        assert model.is_file()
    assert main(["speech-model", "remove", SPEC]) == 0
    assert capsys.readouterr().out == "missing\n"
    assert not folder.exists()


def test_already_absent_model_is_a_success(folder, capsys):
    assert main(["speech-model", "remove", SPEC]) == 0
    assert capsys.readouterr().out == "missing\n"
