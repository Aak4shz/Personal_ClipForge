"""Unit tests for the dashboard counter invariant (Phase 12, FR-DASH-02)."""

from __future__ import annotations

import pytest

from clipforge.monitoring.counters import assert_counter_invariant, counter_snapshot


def test_snapshot_sums_to_total() -> None:
    snap = counter_snapshot(10, completed=4, active=1, pending=3, failed=1, review=1)
    assert snap == {
        "total": 10,
        "completed": 4,
        "active": 1,
        "pending": 3,
        "failed": 1,
        "review": 1,
    }
    assert sum(snap[k] for k in ("completed", "active", "pending", "failed", "review")) == 10


def test_zero_total_is_valid() -> None:
    assert_counter_invariant(0, completed=0, active=0, pending=0, failed=0, review=0)


def test_violation_raises_runtime_error() -> None:
    with pytest.raises(RuntimeError, match="counter invariant"):
        assert_counter_invariant(10, completed=4, active=1, pending=3, failed=1, review=0)
