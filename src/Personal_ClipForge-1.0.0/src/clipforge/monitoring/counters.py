"""Dashboard counter invariant (Phase 12, FR-DASH-02, RULE-74).

Every clip is in exactly one bucket: completed, active, pending, failed, or
review. A dashboard sample that does not add up is a programming error, not a
user-facing condition, so it raises RuntimeError.
"""

from __future__ import annotations


def counter_snapshot(
    total: int,
    completed: int,
    active: int,
    pending: int,
    failed: int,
    review: int,
) -> dict[str, int]:
    """Return the five buckets plus the total as a plain dict."""
    return {
        "total": total,
        "completed": completed,
        "active": active,
        "pending": pending,
        "failed": failed,
        "review": review,
    }


def assert_counter_invariant(
    total: int,
    completed: int,
    active: int,
    pending: int,
    failed: int,
    review: int,
) -> None:
    """Raise RuntimeError when the five buckets do not sum to the total."""
    seen = completed + active + pending + failed + review
    if seen != total:
        raise RuntimeError(
            "counter invariant violated: "
            f"completed={completed} active={active} pending={pending} "
            f"failed={failed} review={review} sum={seen} total={total}"
        )
