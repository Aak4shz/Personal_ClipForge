"""Unit tests for encode stall detection (Phase 10, FR-FT-08).

No progress for N seconds counts as a stall.
"""

from __future__ import annotations

import time

from clipforge.manager.watchdog import ProgressWatchdog


def test_watchdog_not_stalled_just_after_tick() -> None:
    w = ProgressWatchdog(stall_seconds=5.0)
    w.tick()
    assert w.is_stalled() is False
    assert w.elapsed() < 5.0


def test_watchdog_becomes_stalled_after_stall_seconds() -> None:
    w = ProgressWatchdog(stall_seconds=0.05)
    w.tick()
    assert w.is_stalled() is False
    time.sleep(0.1)
    assert w.is_stalled() is True


def test_watchdog_tick_resets_stall() -> None:
    w = ProgressWatchdog(stall_seconds=0.05)
    w.tick()
    time.sleep(0.1)
    assert w.is_stalled() is True
    w.tick()
    assert w.is_stalled() is False
