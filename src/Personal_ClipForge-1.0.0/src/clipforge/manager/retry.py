"""Retry budget and schedule for fault tolerance (Phase 10, FR-FT-02, RULE-15).

Caps are law — changing one is a blueprint change, not a code change:
1 initial attempt plus at most 3 fault retries, at most 4 size attempts,
at most 8 total FFmpeg runs per clip. Delay schedule: 2, 5, 10 seconds.
"""

from __future__ import annotations

from dataclasses import dataclass

from clipforge.core.constants import (
    MAX_FAULT_RETRIES,
    MAX_SIZE_ATTEMPTS,
    MAX_TOTAL_ENCODES,
    RETRY_DELAYS_SECONDS,
)


@dataclass(frozen=True)
class RetryBudget:
    """Remaining retry budget for one clip.

    ``size_attempts`` counts oversize recalculations, ``fault_retries`` counts
    transient-fault retries, ``total_encodes`` counts every FFmpeg run
    (pass 1, pass 2, and every retry) against the 8-run cap.
    """

    size_attempts: int
    fault_retries: int
    total_encodes: int

    def can_retry_fault(self, fault_retries_config: int) -> bool:
        """True if another transient-fault retry is within all caps."""
        return (
            self.fault_retries < fault_retries_config
            and self.fault_retries < MAX_FAULT_RETRIES
            and self.total_encodes < MAX_TOTAL_ENCODES
        )

    def can_retry_size(self, size_attempts_config: int) -> bool:
        """True if another oversize recalculation is within all caps."""
        return (
            self.size_attempts < size_attempts_config
            and self.size_attempts < MAX_SIZE_ATTEMPTS
            and self.total_encodes < MAX_TOTAL_ENCODES
        )

    def can_afford_encode(self) -> bool:
        """True if one more FFmpeg run fits under the total cap."""
        return self.total_encodes < MAX_TOTAL_ENCODES


def next_fault_delay(fault_retries: int) -> float:
    """Return the delay in seconds before retry number ``fault_retries``.

    The schedule is fixed: retry 1 waits 2 s, retry 2 waits 5 s, retry 3
    waits 10 s. If ``fault_retries`` is beyond the table, returns the last
    entry so callers never index out of range.
    """
    if not RETRY_DELAYS_SECONDS:
        return 0.0
    idx = min(max(fault_retries - 1, 0), len(RETRY_DELAYS_SECONDS) - 1)
    return RETRY_DELAYS_SECONDS[idx]


def record_fault(budget: RetryBudget) -> RetryBudget:
    """Return a new budget with one fault retry and one total encode recorded."""
    return RetryBudget(
        size_attempts=budget.size_attempts,
        fault_retries=budget.fault_retries + 1,
        total_encodes=budget.total_encodes + 1,
    )


def record_size(budget: RetryBudget) -> RetryBudget:
    """Return a new budget with one size attempt and one total encode recorded."""
    return RetryBudget(
        size_attempts=budget.size_attempts + 1,
        fault_retries=budget.fault_retries,
        total_encodes=budget.total_encodes + 1,
    )


def record_encode(budget: RetryBudget) -> RetryBudget:
    """Return a new budget with one total encode recorded."""
    return RetryBudget(
        size_attempts=budget.size_attempts,
        fault_retries=budget.fault_retries,
        total_encodes=budget.total_encodes + 1,
    )
