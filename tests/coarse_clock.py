"""Run a test with the clock a Windows host has, on any host.

time.monotonic and time.perf_counter on Windows advance in steps of about
15.6 ms (the system timer tick), so two reads a few milliseconds apart are
often equal. A test that only passes when they differ passes on macOS and
Linux and fails on the Windows runner. `as_windows_clock` rounds both clocks
down to 15.625 ms steps for the rest of the test, so macOS and Linux CI see
the same equal readings.
"""

from __future__ import annotations

import math
import time

TICK_S = 0.015625  # 1/64 s, the default Windows timer resolution


def as_windows_clock(monkeypatch) -> None:
    """Make time.monotonic and time.perf_counter tick like Windows."""
    mono, perf = time.monotonic, time.perf_counter
    monkeypatch.setattr(time, "monotonic", lambda: math.floor(mono() / TICK_S) * TICK_S)
    monkeypatch.setattr(time, "perf_counter", lambda: math.floor(perf() / TICK_S) * TICK_S)
