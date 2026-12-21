"""Offline regressions for FixtureApp benchmark setup (no Mac, capture, or input)."""

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from freefall import bench_live
from freefall.audio.sources import write_wav
from freefall.commands import Command, parse_all
from freefall.config import Config


class StubProcess:
    def __init__(self, output=b"", returncode=0):
        self.output = output
        self.returncode = returncode

    async def communicate(self):
        return self.output, b""

    async def wait(self):
        return self.returncode


def make_bench(tmp_path):
    return bench_live.Bench(Config(), freefall=tmp_path / "freefall", fixture=tmp_path / "fixture", out_dir=tmp_path)


@pytest.mark.parametrize("source_rate", [16_000, 24_000, 44_100, 48_000])
def test_read_wav_preserves_speech_timing_at_wire_rate(tmp_path, source_rate):
    path = tmp_path / "request.wav"
    half_second = source_rate // 2
    source = b"\x00\x00" * half_second + b"\x00\x10" * half_second
    write_wav(path, source, source_rate)

    pcm, rate = bench_live.read_wav(path)
    assert rate == 24_000
    assert len(pcm) == 24_000 * 2  # one second of PCM16
    assert any(pcm[len(pcm) // 2 :])
    assert bench_live.voiced_span(pcm, rate) == pytest.approx((0.5, 1.0))
    if source_rate == 24_000:
        assert pcm == source


def test_calibration_uses_target_crop_only_for_scripts(monkeypatch, tmp_path):
    calls = []

    async def subprocess(_binary, subcommand, *args, **_kwargs):
        calls.append((subcommand, *args))
        if subcommand == "locate":
            ident = args[args.index("--id") + 1]
            positions = {"search-field": (b"1000 565", b"42 54"), "result-2": (b"940 623", b"28 151")}
            return StubProcess(positions[ident]["--in-app-frame" in args])
        if subcommand == "read":
            assert args == ("--app", "FixtureApp", "--id", "result-label")
            return StubProcess(bench_live.EXPECT_SEARCH.encode())
        return StubProcess()

    monkeypatch.setattr(bench_live.asyncio, "create_subprocess_exec", subprocess)
    monkeypatch.setattr(bench_live.asyncio, "sleep", AsyncMock())
    bench = make_bench(tmp_path)
    monkeypatch.setattr(bench, "fixture_up", AsyncMock())

    scripts = asyncio.run(bench.calibrate())
    # The preparatory local operation still uses display pixels.
    assert [call for call in calls if call[0] == "act"] == [
        ("act", "--mode", "background", "--app", "FixtureApp", "click 1000 565", 'type "Jev"', "press enter")
    ]
    assert all(call[1:3] == ("--app", "FixtureApp") for call in calls if call[0] == "locate")
    commands = [parse_all(script, width=436, height=356) for script in scripts]
    assert all(isinstance(command, Command) for turn in commands for command in turn)
    assert [turn[0].raw for turn in commands] == ["click 42 54", "click 28 151"]


@pytest.mark.parametrize(("output", "returncode"), [(b"", 1), (b"not coords", 0), (b"11 23", 1)])
def test_calibration_does_not_act_without_valid_lookup(monkeypatch, tmp_path, output, returncode):
    calls = []

    async def subprocess(_binary, subcommand, *_args, **_kwargs):
        calls.append(subcommand)
        return StubProcess(output, returncode)

    monkeypatch.setattr(bench_live.asyncio, "create_subprocess_exec", subprocess)
    monkeypatch.setattr(bench_live.asyncio, "sleep", AsyncMock())
    bench = make_bench(tmp_path)
    monkeypatch.setattr(bench, "fixture_up", AsyncMock())

    with pytest.raises(RuntimeError, match="calibration failed"):
        asyncio.run(bench.calibrate())
    assert "act" not in calls


def test_calibration_reports_failed_fixture_preparation(monkeypatch, tmp_path):
    calls = []

    async def subprocess(_binary, subcommand, *_args, **_kwargs):
        calls.append(subcommand)
        return StubProcess(b"1000 565") if subcommand == "locate" else StubProcess(returncode=1)

    monkeypatch.setattr(bench_live.asyncio, "create_subprocess_exec", subprocess)
    monkeypatch.setattr(bench_live.asyncio, "sleep", AsyncMock())
    bench = make_bench(tmp_path)
    monkeypatch.setattr(bench, "fixture_up", AsyncMock())

    with pytest.raises(RuntimeError, match="could not prepare FixtureApp"):
        asyncio.run(bench.calibrate())
    assert calls == ["locate", "act"]


def test_calibration_requires_fixture_readback_even_after_zero_exit(monkeypatch, tmp_path):
    calls = []

    async def subprocess(_binary, subcommand, *args, **_kwargs):
        calls.append((subcommand, *args))
        if subcommand == "locate":
            return StubProcess(b"1000 565")
        if subcommand == "act":
            # The native act prints individual command failures but exits zero.
            return StubProcess(b"  FAIL press enter  via=ax error=not handled")
        return StubProcess(b"No search yet")

    monkeypatch.setattr(bench_live.asyncio, "create_subprocess_exec", subprocess)
    monkeypatch.setattr(bench_live.asyncio, "sleep", AsyncMock())
    bench = make_bench(tmp_path)
    monkeypatch.setattr(bench, "fixture_up", AsyncMock())

    with pytest.raises(RuntimeError, match="FixtureApp did not show"):
        asyncio.run(bench.calibrate())
    assert [call[0] for call in calls] == ["locate", "act", "read"]


@pytest.mark.parametrize("override", [False, True])
def test_bench_picks_bundled_native_client_or_override(monkeypatch, tmp_path, override):
    from freefall.cli import build_parser

    root = tmp_path / "repo"
    monkeypatch.setattr(bench_live, "__file__", str(root / "src/freefall/bench_live.py"))
    build = root / "app/build"
    build.mkdir(parents=True)
    (build / "FixtureApp.app").mkdir()
    # Spelled as one path so the public export renames it with the default.
    expected = tmp_path / "chosen-client" if override else root / "app/build/freefall-client"
    expected.touch()
    argv = ["bench", "live", "--wav", "synthetic.wav", "--out-dir", str(tmp_path)]
    if override:
        argv.extend(["--freefall", str(expected)])
    args = build_parser().parse_args(argv)
    monkeypatch.setattr(bench_live, "read_wav", lambda _path: (b"\x00\x00" * 480, 24000))

    class NativeClientSelected(Exception):
        pass

    def bench(_cfg, *, freefall: Path, fixture, out_dir):
        assert freefall == expected
        assert fixture == build / "FixtureApp.app"
        raise NativeClientSelected

    monkeypatch.setattr(bench_live, "Bench", bench)
    with pytest.raises(NativeClientSelected):
        asyncio.run(bench_live.bench_live(args, Config()))


# ------------------------------------------------------- latency reporting (#72)
def run(mode="planner", i=1, client="headless", ok=True, **ms):
    r = bench_live.RunResult(mode, i, client, ok=ok)
    for k, v in ms.items():
        setattr(r, k, v)
    return r


def test_p95_is_nearest_rank_and_skips_missing_values():
    assert bench_live.p95([]) is None
    assert bench_live.p95([None, 7]) == 7
    assert bench_live.p95(range(1, 21)) == 19  # 20 runs: the 19th
    assert bench_live.p95(range(1, 11)) == 10  # under 20 runs: the slowest
    assert bench_live.spread([-120, 300, None, 80]) == "80 / 300 (3)"  # negative: acted before speech ended


def test_first_action_marks_split_where_the_time_went():
    r = run()
    bench_live.first_marks(
        r,
        [
            dict(line="click 1 2", frame_t=10.0, decided_t=11.25, posted_t=11.3, acked_t=11.32),
            dict(line="press enter", frame_t=12.0, decided_t=13.0, posted_t=13.1, acked_t=13.2),
        ],
    )
    assert (r.first_frame, r.first_decided, r.first_posted, r.first_acked) == (10.0, 11.25, 11.3, 11.32)
    assert (r.frame_to_decided_ms, r.decided_to_posted_ms, r.posted_to_acked_ms) == (1250, 50, 20)
    r = run()
    bench_live.first_marks(r, [dict(line="click 1 2", frame_t=10.0, decided_t=11.0, posted_t=None, acked_t=11.5)])
    assert r.frame_to_decided_ms == 1000 and r.decided_to_posted_ms is None and r.posted_to_acked_ms is None


def test_summary_and_table_report_runs_success_rate_median_p95_and_failures():
    results = [
        run(i=1, end_to_first_ms=-200, end_to_verified_ms=4000, decided_to_posted_ms=40),
        run(i=2, end_to_first_ms=300, end_to_verified_ms=5000, decided_to_posted_ms=60),
        run(i=3, ok=False, end_to_first_ms=900),
        run(i=1, client="overlay", end_to_first_ms=500, decided_to_posted_ms=650),
    ]
    results[2].notes.append("TimeoutError: no result")
    rows = {(row["mode"], row["client"]): row for row in bench_live.summary(results)}
    head = rows[("planner", "headless")]
    assert head["runs"] == 3 and head["verified"] == 2 and head["success_rate"] == 0.667
    assert head["failed_runs"] == [3]
    assert head["end_to_first_ms"] == {"n": 3, "median": 300, "p95": 900}
    assert head["decided_to_posted_ms"] == {"n": 2, "median": 50.0, "p95": 60}
    assert rows[("planner", "overlay")]["decided_to_posted_ms"]["median"] == 650

    text = bench_live.table(results)
    assert "| planner | planner (overlay) |" in text
    assert "| Runs verified (success rate) | 2/3 (67%) | 1/1 (100%) |" in text
    assert "| Speech end -> first action (ms), median / p95 (n) | 300 / 900 (3) | 500 / 500 (1) |" in text
    assert "model response -> input posted" in text
    assert "planner run 3: TimeoutError: no result" in text  # failures stay visible


def test_overlay_client_runs_the_same_client_with_the_companion():
    bench = bench_live.Bench(Config(), freefall=Path("/x/freefall"), fixture=Path("/x/F.app"), out_dir=Path("/x"))
    bench.port = 9
    headless = bench.client_args()
    assert "--overlay" not in headless
    assert headless[:4] == [str(Path("/x/freefall")), "connect", "--brain", "ws://127.0.0.1:9"]
    assert bench.client_args("overlay") == headless + ["--overlay"]
    with pytest.raises(ValueError, match="unknown client"):
        bench.client_args("app")


def test_bench_runs_each_client_and_writes_the_summary(monkeypatch, tmp_path):
    import json

    from freefall.cli import build_parser

    monkeypatch.setattr(bench_live, "__file__", str(tmp_path / "src/freefall/bench_live.py"))
    (tmp_path / "app/build/FixtureApp.app").mkdir(parents=True)
    (tmp_path / "app/build/freefall-client").touch()
    monkeypatch.setattr(bench_live, "read_wav", lambda _path: (b"\x00\x00" * 480, 24000))
    monkeypatch.setattr(bench_live.subprocess, "run", lambda *a, **k: None)
    seen = []

    class FakeBench(bench_live.Bench):
        async def start_brain(self):
            self.server = type("S", (), {"close": lambda self: None})()

        async def run_one(self, mode, i, *_a, client="headless", **_k):
            seen.append((mode, client, i))
            return run(mode, i, client, ok=client == "headless", end_to_first_ms=100 * i)

    monkeypatch.setattr(bench_live, "Bench", FakeBench)
    args = build_parser().parse_args(
        [
            "bench",
            "live",
            "--wav",
            "x.wav",
            "--out-dir",
            str(tmp_path),
            "--runs",
            "2",
            "--modes",
            "planner",
            "--planner",
            "fake:other",
            "--clients",
            "headless,overlay",
            "--pause",
            "0",
        ]
    )
    assert asyncio.run(bench_live.bench_live(args, Config())) == 1  # an overlay run failed
    assert seen == [
        ("planner", "headless", 1),
        ("planner", "overlay", 1),
        ("planner", "headless", 2),
        ("planner", "overlay", 2),
    ]
    data = json.loads((tmp_path / "results.json").read_text())
    assert [(row["client"], row["runs"], row["verified"]) for row in data["summary"]] == [
        ("headless", 2, 2),
        ("overlay", 2, 0),
    ]
    assert len(data["runs"]) == 4 and {r["client"] for r in data["runs"]} == {"headless", "overlay"}


def test_bench_refuses_an_unknown_client_before_any_run(monkeypatch, tmp_path):
    from freefall.cli import build_parser

    monkeypatch.setattr(bench_live, "__file__", str(tmp_path / "src/freefall/bench_live.py"))
    (tmp_path / "app/build/FixtureApp.app").mkdir(parents=True)
    (tmp_path / "app/build/freefall-client").touch()
    monkeypatch.setattr(bench_live, "read_wav", lambda _path: (b"\x00\x00" * 480, 24000))

    class FakeBench(bench_live.Bench):
        async def start_brain(self):
            raise AssertionError("started a brain for a bad --clients")

    monkeypatch.setattr(bench_live, "Bench", FakeBench)
    args = build_parser().parse_args(
        [
            "bench",
            "live",
            "--wav",
            "x.wav",
            "--out-dir",
            str(tmp_path),
            "--planner",
            "fake:other",
            "--clients",
            "headless,app",
        ]
    )
    assert asyncio.run(bench_live.bench_live(args, Config())) == 2
