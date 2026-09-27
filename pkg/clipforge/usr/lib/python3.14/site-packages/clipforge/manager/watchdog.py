"""Stall detection for encode progress (Phase 10, FR-FT-08).

Watches progress frames from ``-progress pipe:1``. If no progress arrives
for ``stall_seconds``, the encode is considered stalled — a transient fault
that may be retried instead of hanging forever.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field


@dataclass
class ProgressWatchdog:
    """Tracks FFmpeg progress and reports stalls.

    Call :meth:`tick` whenever a progress frame arrives.
    :meth:`is_stalled` is True once ``stall_seconds`` have elapsed without a
    tick.
    """

    stall_seconds: float
    _last_tick: float = field(default_factory=time.monotonic)

    def tick(self) -> None:
        """Record that progress was just observed."""
        self._last_tick = time.monotonic()

    def elapsed(self) -> float:
        """Seconds since the last progress tick."""
        return time.monotonic() - self._last_tick

    def is_stalled(self) -> bool:
        """Return True when no progress has arrived for ``stall_seconds``."""
        return self.elapsed() >= self.stall_seconds
