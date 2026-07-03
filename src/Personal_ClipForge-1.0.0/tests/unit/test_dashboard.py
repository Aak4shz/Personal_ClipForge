"""Unit tests for the Rich live dashboard (Phase 12, FR-DASH-01..04)."""

from __future__ import annotations

import io
import json
from typing import cast

import pytest
from rich.console import Console

from clipforge.encoding.progress import ProgressFrame
from clipforge.monitoring.dashboard import Dashboard


def _string_console() -> tuple[Console, io.StringIO]:
    buffer = io.StringIO()
    return Console(file=buffer, force_terminal=False, width=120), buffer


def test_plain_mode_prints_clip_lines() -> None:
    console, buffer = _string_console()
    dash = Dashboard(console, total_clips=3, enabled=True)
    dash.start()
    dash.on_clip_start(1, 3)
    dash.on_clip_done(1, "COMPLETED", 1000)
    dash.close()
    out = buffer.getvalue()
    assert "clip 1/3" in out
    assert "COMPLETED" in out


def test_disabled_dashboard_prints_nothing() -> None:
    console, buffer = _string_console()
    dash = Dashboard(console, total_clips=3, enabled=False)
    dash.start()
    dash.on_clip_start(1, 3)
    dash.on_clip_progress(1, ProgressFrame(speed=1.0, out_time_us=5_000_000))
    dash.on_clip_done(1, "COMPLETED", 1000)
    dash.close()
    assert buffer.getvalue() == ""


def test_json_mode_emits_parseable_lines(capsys: pytest.CaptureFixture[str]) -> None:
    console = Console()
    dash = Dashboard(console, total_clips=2, json_progress=True)
    dash.start()
    dash.on_clip_start(1, 2)
    dash.on_clip_progress(1, ProgressFrame(speed=2.0, out_time_us=5_000_000))
    dash.on_clip_done(1, "COMPLETED", 1000)
    dash.close()

    captured = capsys.readouterr()
    events = [json.loads(line) for line in captured.out.splitlines() if line.strip()]
    kinds = [event["event"] for event in events]
    assert kinds[0] == "start"
    assert "clip_start" in kinds
    assert "progress" in kinds
    assert "clip_done" in kinds
    assert kinds[-1] == "end"


def test_snapshot_counters_add_up() -> None:
    console, _buffer = _string_console()
    dash = Dashboard(console, total_clips=4, enabled=True)
    dash.start()
    dash.on_clip_start(1, 4)
    dash.on_clip_done(1, "COMPLETED", 1000)
    dash.on_clip_start(2, 4)
    dash.on_clip_done(2, "FAILED", 0, "boom")
    dash.on_clip_start(3, 4)
    dash.on_clip_done(3, "NEEDS_REVIEW", 900)

    snapshot = dash.render_snapshot()
    counters = cast(dict[str, int], snapshot["counters"])
    assert isinstance(counters, dict)
    assert counters["completed"] == 1
    assert counters["failed"] == 1
    assert counters["review"] == 1
    assert counters["active"] == 0
    assert counters["pending"] == 1
    assert sum(counters[k] for k in ("completed", "active", "pending", "failed", "review")) == 4


def test_eta_is_positive_after_progress() -> None:
    console, _buffer = _string_console()
    dash = Dashboard(console, total_clips=3, enabled=True, clip_duration_seconds=10.0)
    dash.start()
    dash.on_clip_start(1, 3)
    dash.on_clip_progress(1, ProgressFrame(speed=1.0, out_time_us=5_000_000))
    eta = dash.render_snapshot()["eta_seconds"]
    assert isinstance(eta, float)
    assert 4.0 <= eta <= 30.0

def test_non_tty_never_enables_live() -> None:
    console, _buffer = _string_console()
    dash = Dashboard(console, total_clips=2, enabled=True)
    assert dash.live_enabled is False
