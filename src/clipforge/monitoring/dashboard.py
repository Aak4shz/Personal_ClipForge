"""Rich live dashboard with plain and JSON fallbacks (Phase 12, FR-DASH-01..04).

The dashboard is a consumer only: it reads scheduler callbacks and never acts on
a job. Without a TTY it prints plain log lines; with --json-progress it emits
one JSON object per line for machines. --no-dashboard forces plain lines.
"""

from __future__ import annotations

import json
import shutil
import time
from pathlib import Path
from typing import Any

import psutil  # type: ignore[import-untyped]
from rich.console import Console, Group
from rich.live import Live
from rich.progress_bar import ProgressBar
from rich.table import Table
from rich.text import Text

from clipforge.core.constants import MAX_CLIP_SIZE_BYTES
from clipforge.encoding.progress import ProgressFrame
from clipforge.monitoring.counters import assert_counter_invariant, counter_snapshot

_PROGRESS_THROTTLE_SECONDS = 0.5


class Dashboard:
    """Render job progress to a terminal, plain lines, or JSON events."""

    def __init__(
        self,
        console: Console,
        total_clips: int,
        enabled: bool = True,
        json_progress: bool = False,
        no_dashboard: bool = False,
        clip_duration_seconds: float = 10.0,
        max_size_bytes: int = MAX_CLIP_SIZE_BYTES,
        output_dir: Path | None = None,
    ) -> None:
        self.console = console
        self.total_clips = total_clips
        self.enabled = enabled
        self.json_progress = json_progress
        self.no_dashboard = no_dashboard
        self.clip_duration_seconds = clip_duration_seconds
        self.max_size_bytes = max_size_bytes
        self.output_dir = output_dir

        self.live_enabled = (
            enabled and not no_dashboard and not json_progress and bool(console.is_terminal)
        )
        self._live: Live | None = None
        self._started_at = time.monotonic()
        self._last_emit = 0.0
        self._last_progress_emit = 0.0
        self._current_index: int | None = None
        self._completed = 0
        self._failed = 0
        self._review = 0
        self._last_size_bytes = 0
        self._speed = 0.0
        self._out_time_seconds = 0.0

    # -- lifecycle ---------------------------------------------------------

    def start(self) -> None:
        if not self.enabled:
            return
        if self.json_progress:
            self._emit({"event": "start", "total_clips": self.total_clips})
            return
        if self.live_enabled:
            self._live = Live(
                self._render(),
                console=self.console,
                refresh_per_second=8,
                transient=False,
            )
            self._live.start()
        else:
            self.console.print(f"batch: {self.total_clips} clip(s)")

    def close(self, state: str | None = None) -> None:
        if not self.enabled:
            return
        if self.json_progress:
            self._emit(
                {
                    "event": "end",
                    **({"state": state} if state is not None else {}),
                    "total_clips": self.total_clips,
                    "completed": self._completed,
                    "failed": self._failed,
                    "review": self._review,
                }
            )
            return
        if self._live is not None:
            self._live.update(self._render())
            self._live.stop()
            self._live = None
        else:
            self.console.print(
                f"done: {self._completed} completed, {self._failed} failed, {self._review} review"
            )

    # -- scheduler callbacks ----------------------------------------------

    def on_clip_start(self, index: int, total: int) -> None:
        if not self.enabled:
            return
        self._current_index = index
        self._speed = 0.0
        self._out_time_seconds = 0.0
        if self.json_progress:
            self._emit({"event": "clip_start", "index": index, "total_clips": total})
            return
        if self.live_enabled:
            self._refresh(force=True)
        else:
            self.console.print(f"clip {index}/{total} started")

    def on_job_started(self, job_id: int) -> None:
        if self.enabled and self.json_progress:
            self._emit({"event": "job_started", "job_id": job_id})

    def on_clip_phase(self, index: int, phase: str, attempt: int) -> None:
        """Expose detailed stages only to machine readers."""
        if self.enabled and self.json_progress:
            self._emit({"event": "clip_phase", "index": index, "phase": phase, "attempt": attempt})

    def on_clip_progress(self, index: int, frame: ProgressFrame) -> None:
        if not self.enabled:
            return
        self._speed = frame.speed
        self._out_time_seconds = frame.out_time_seconds
        if self.json_progress:
            now = time.monotonic()
            if now - self._last_progress_emit >= _PROGRESS_THROTTLE_SECONDS:
                self._last_progress_emit = now
                self._emit(
                    {
                        "event": "progress",
                        "index": index,
                        "percent": self._clip_percent(),
                        "speed": round(frame.speed, 3),
                        "eta_seconds": self._round_eta(self.eta_seconds),
                    }
                )
            return
        if self.live_enabled:
            self._refresh()

    def on_clip_done(
        self,
        index: int,
        state: str,
        size_bytes: int,
        error: str | None = None,
    ) -> None:
        if not self.enabled:
            return
        self._last_size_bytes = size_bytes
        if state == "COMPLETED":
            self._completed += 1
        elif state == "NEEDS_REVIEW":
            self._review += 1
        else:
            self._failed += 1
        self._current_index = None
        if self.json_progress:
            self._emit(
                {
                    "event": "clip_done",
                    "index": index,
                    "state": state,
                    "size_bytes": size_bytes,
                    "error": error,
                }
            )
            return
        if self.live_enabled:
            self._refresh(force=True)
        else:
            detail = f" ({size_bytes:,} B)" if size_bytes else ""
            suffix = f": {error}" if error else ""
            self.console.print(f"clip {index}/{self.total_clips} {state}{detail}{suffix}")

    # -- rendering ---------------------------------------------------------

    def render_snapshot(self) -> dict[str, object]:
        """Return the current counters, ETA, speed, size, and vitals."""
        active = 1 if self._current_index is not None else 0
        pending = self.total_clips - self._completed - active - self._failed - self._review
        assert_counter_invariant(
            self.total_clips,
            self._completed,
            active,
            pending,
            self._failed,
            self._review,
        )
        return {
            "counters": counter_snapshot(
                self.total_clips,
                self._completed,
                active,
                pending,
                self._failed,
                self._review,
            ),
            "current_index": self._current_index,
            "percent": self._clip_percent(),
            "speed": self._speed,
            "eta_seconds": self._round_eta(self.eta_seconds),
            "last_size_bytes": self._last_size_bytes,
            "max_size_bytes": self.max_size_bytes,
            "vitals": self._vitals(),
        }

    @property
    def eta_seconds(self) -> float | None:
        if self._speed <= 0:
            return None
        remaining_current = max(0.0, self.clip_duration_seconds - self._out_time_seconds)
        pending = max(
            0,
            self.total_clips
            - self._completed
            - self._failed
            - self._review
            - (1 if self._current_index is not None else 0),
        )
        per_clip = self.clip_duration_seconds / self._speed
        return remaining_current / self._speed + pending * per_clip

    def _clip_percent(self) -> float:
        if self.clip_duration_seconds <= 0:
            return 0.0
        return min(100.0, 100.0 * self._out_time_seconds / self.clip_duration_seconds)

    @staticmethod
    def _round_eta(value: float | None) -> float | None:
        return None if value is None else round(value, 1)

    def _render(self) -> Group:
        processed = self._completed + self._failed + self._review
        bar = ProgressBar(total=max(1, self.total_clips), completed=processed)
        rows = Table.grid(padding=(0, 2))
        rows.add_column(style="bold cyan", no_wrap=True)
        rows.add_column()

        current = (
            f"clip {self._current_index}/{self.total_clips}"
            if self._current_index is not None
            else f"{processed}/{self.total_clips} processed"
        )
        eta = self._round_eta(self.eta_seconds)
        eta_text = "--" if eta is None else f"{eta:.0f}s"
        speed = f"{self._speed:.2f}x" if self._speed > 0 else "--"
        size_mib = self._last_size_bytes / (1024 * 1024)
        max_mib = self.max_size_bytes / (1024 * 1024)
        vitals = self._vitals()
        vitals_text = " ".join(
            f"{name}: {value}"
            for name, value in (
                ("CPU", vitals.get("cpu_percent")),
                ("RAM", vitals.get("ram_percent")),
                ("disk free", vitals.get("disk_free_gib")),
            )
            if value is not None
        )

        rows.add_row("Progress", bar)
        rows.add_row("Current", current)
        rows.add_row("Speed / ETA", f"{speed} / {eta_text}")
        rows.add_row("Last clip", f"{size_mib:.2f} MiB of {max_mib:.2f} MiB")
        rows.add_row(
            "Counters",
            f"done {self._completed}  failed {self._failed}  review {self._review}",
        )
        if vitals_text:
            rows.add_row("Vitals", vitals_text)
        return Group(Text("ClipForge", style="bold green"), rows)

    def _refresh(self, force: bool = False) -> None:
        if self._live is None:
            return
        now = time.monotonic()
        if force or now - self._last_emit >= _PROGRESS_THROTTLE_SECONDS:
            self._last_emit = now
            self._live.update(self._render())

    def _emit(self, payload: dict[str, Any]) -> None:
        self._last_emit = time.monotonic()
        self.console.file.write(json.dumps(payload, sort_keys=True) + "\n")
        self.console.file.flush()

    def _vitals(self) -> dict[str, float]:
        """Best-effort CPU, RAM, and disk vitals; never fail a job."""
        try:
            usage = shutil.disk_usage(str(self.output_dir)) if self.output_dir else None
            return {
                "cpu_percent": float(psutil.cpu_percent(interval=None)),
                "ram_percent": float(psutil.virtual_memory().percent),
                "disk_free_gib": (round(usage.free / (1024**3), 1) if usage is not None else 0.0),
            }
        except Exception:
            return {}
