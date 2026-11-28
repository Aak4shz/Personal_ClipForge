"""Unit tests for retry budget and schedule (Phase 10, FR-FT-02, RULE-15).

Caps are law: 3 fault retries, 4 size attempts, 8 total encodes.
"""

from __future__ import annotations

from clipforge.manager.retry import (
    RetryBudget,
    next_fault_delay,
    record_encode,
    record_fault,
    record_size,
)


def test_initial_budget_fits_within_all_caps() -> None:
    b = RetryBudget(size_attempts=0, fault_retries=0, total_encodes=0)
    assert b.can_retry_fault(fault_retries_config=3) is True
    assert b.can_retry_size(size_attempts_config=4) is True
    assert b.can_afford_encode() is True


def test_fault_retries_cap_at_three() -> None:
    b = RetryBudget(size_attempts=0, fault_retries=3, total_encodes=3)
    assert b.can_retry_fault(fault_retries_config=3) is False


def test_size_attempts_cap_at_four() -> None:
    b = RetryBudget(size_attempts=4, fault_retries=0, total_encodes=0)
    assert b.can_retry_size(size_attempts_config=4) is False


def test_total_encodes_cap_at_eight_blocks_all_retries() -> None:
    b = RetryBudget(size_attempts=0, fault_retries=0, total_encodes=8)
    assert b.can_retry_fault(fault_retries_config=3) is False
    assert b.can_retry_size(size_attempts_config=4) is False
    assert b.can_afford_encode() is False


def test_fault_retries_cannot_exceed_total_encode_cap() -> None:
    # 7 encodes used; even with fault retries left, only one more run fits.
    b = RetryBudget(size_attempts=0, fault_retries=0, total_encodes=7)
    assert b.can_retry_fault(fault_retries_config=3) is True
    assert b.can_afford_encode() is True
    # After using that last encode, nothing else fits.
    b2 = record_fault(b)
    assert b2.total_encodes == 8
    assert b2.can_retry_fault(fault_retries_config=3) is False


def test_record_fault_and_record_size_increment_correctly() -> None:
    b = RetryBudget(size_attempts=0, fault_retries=0, total_encodes=0)
    b = record_fault(b)
    assert b.fault_retries == 1 and b.total_encodes == 1 and b.size_attempts == 0
    b = record_size(b)
    assert b.size_attempts == 1 and b.total_encodes == 2 and b.fault_retries == 1


def test_record_encode_increments_only_total() -> None:
    b = RetryBudget(size_attempts=2, fault_retries=1, total_encodes=5)
    b = record_encode(b)
    assert b.total_encodes == 6
    assert b.size_attempts == 2
    assert b.fault_retries == 1


def test_next_fault_delay_schedule_is_two_five_ten() -> None:
    assert next_fault_delay(1) == 2.0
    assert next_fault_delay(2) == 5.0
    assert next_fault_delay(3) == 10.0


def test_next_fault_delay_clamps_beyond_table() -> None:
    assert next_fault_delay(100) == 10.0
    assert next_fault_delay(0) == 2.0
