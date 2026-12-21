"""Blank directory settings must never silently select the working directory."""

import json

import pytest

from freefall import cli
from freefall.config import ConfigError, load_config


@pytest.mark.parametrize("name", ["data_dir", "runs_dir"])
@pytest.mark.parametrize("source", ["toml", "environment", "override"])
def test_blank_storage_directory_names_the_setting(tmp_path, monkeypatch, name, source):
    path = tmp_path / "config.toml"
    path.write_text(f'{name} = ""\n' if source == "toml" else "", encoding="utf-8")
    env = f"FREEFALL_{name.upper()}"
    monkeypatch.delenv(env, raising=False)
    if source == "environment":
        monkeypatch.setenv(env, " \t")

    with pytest.raises(ConfigError, match=name):
        load_config(path, {name: ""} if source == "override" else None)


def test_an_empty_data_directory_cannot_write_notes_here(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    cfg = tmp_path / "config.toml"
    cfg.write_text('data_dir = "saved"\n', encoding="utf-8")
    monkeypatch.setenv("FREEFALL_DATA_DIR", "")

    assert cli.main(["notes", "--config", str(cfg), "--json", "add", "Mail", "Example"]) == 2
    result = json.loads(capsys.readouterr().out)
    assert not result["ok"] and "data_dir" in result["error"]
    assert not (tmp_path / "app-notes.json").exists()


def test_an_empty_runs_directory_stops_before_session_setup(tmp_path, monkeypatch, capsys):
    cfg = tmp_path / "config.toml"
    cfg.write_text("", encoding="utf-8")
    monkeypatch.setenv("FREEFALL_RUNS_DIR", "")
    monkeypatch.setattr(cli, "_run_async", lambda *_: pytest.fail("started a session"))

    assert cli.main(["run", "--config", str(cfg), "--text", "test", "--dry-run"]) == 2
    assert "runs_dir" in capsys.readouterr().err


def test_only_the_final_paths_matter_and_an_explicit_dot_is_valid(tmp_path, monkeypatch):
    path = tmp_path / "config.toml"
    path.write_text('data_dir = ""\nruns_dir = ""\n', encoding="utf-8")
    monkeypatch.setenv("FREEFALL_DATA_DIR", "my saved data")
    monkeypatch.setenv("FREEFALL_RUNS_DIR", "")

    cfg = load_config(path, {"runs_dir": "."})
    assert (cfg.data_dir, cfg.runs_dir) == ("my saved data", ".")
