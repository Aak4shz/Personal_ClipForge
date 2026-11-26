"""Resource sampler: disk, RAM, and thermal guards (Phase 9, Phase 13).

Pre-flight estimate refuses jobs that cannot fit on disk; runtime checks
before every clip guard disk space, RAM ceiling, and thermal limits without
killing the job unexpectedly (FR-RES-04, NFR-03, NFR-05).
"""

from __future__ import annotations

import os
import shutil
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import psutil  # type: ignore[import-untyped]

from clipforge.core.errors import FatalJobError

DEFAULT_THERMAL_ROOT = Path("/sys/class/thermal")


class DiskFullError(FatalJobError):
    """The target disk cannot hold the job; no clips were harmed (exit 4)."""


@dataclass(frozen=True)
class ResourceGuardDecision:
    """Encoder resource settings after applying the RAM guard."""

    threads: int
    lag_in_frames: int
    throttled: bool
    reason: str | None = None


@dataclass(frozen=True)
class ThermalPauseResult:
    """Outcome of checking or waiting on thermal limits."""

    paused: bool
    cooled: bool
    temperature_c: float | None


def estimate_needed_bytes(clip_count: int, max_size_bytes: int) -> int:
    """Upper bound on bytes the job will consume on disk.

    clips x limit x 1.05, plus a small working margin for .part files.
    """
    return int(clip_count * max_size_bytes * 1.05) + (10 * 1024 * 1024)


def free_bytes(path: Path) -> int:
    """Free bytes on the filesystem holding path."""
    usage = shutil.disk_usage(str(path))
    return usage.free


def assert_disk_fit(output_dir: Path, clip_count: int, max_size_bytes: int) -> None:
    """Raise DiskFullError if the job cannot fit on disk (pre-flight guard)."""
    needed = estimate_needed_bytes(clip_count, max_size_bytes)
    have = free_bytes(output_dir)
    if have < needed:
        raise DiskFullError(
            f"not enough disk space for {clip_count} clips: "
            f"need about {needed // (1024 * 1024)} MiB, have {have // (1024 * 1024)} MiB",
            meaning="the output disk is too small for the whole job",
            fix="point output_dir at a larger disk or free space first",
        )


def available_ram_mb() -> float | None:
    """Return available system memory in MiB, or None if unavailable."""
    try:
        return float(psutil.virtual_memory().available) / (1024 * 1024)
    except Exception:
        return None


def process_ram_mb(pid: int | None = None) -> float | None:
    """Return RSS in MiB for the given process (or current process) plus children."""
    try:
        proc = psutil.Process(pid or os.getpid())
        rss = int(proc.memory_info().rss)
        for child in proc.children(recursive=True):
            try:
                rss += int(child.memory_info().rss)
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        return float(rss) / (1024 * 1024)
    except Exception:
        return None


def apply_ram_guard(
    threads: int,
    lag_in_frames: int,
    max_ram_mb: int,
    *,
    available_mb: float | None = None,
    process_rss_mb: float | None = None,
) -> ResourceGuardDecision:
    """Reduce encoder threads and lookahead lag when under the RAM ceiling (NFR-03).

    Triggers when system available memory falls below ``max_ram_mb`` or when
    the current process footprint meets/exceeds ``max_ram_mb``.
    """
    avail = available_ram_mb() if available_mb is None else available_mb
    rss = process_ram_mb() if process_rss_mb is None else process_rss_mb

    reasons: list[str] = []
    if avail is not None and avail < max_ram_mb:
        reasons.append(f"available RAM {avail:.0f} MiB < limit {max_ram_mb} MiB")
    if rss is not None and rss >= max_ram_mb:
        reasons.append(f"process RSS {rss:.0f} MiB >= limit {max_ram_mb} MiB")

    if not reasons:
        return ResourceGuardDecision(
            threads=threads,
            lag_in_frames=lag_in_frames,
            throttled=False,
        )

    guarded_threads = max(1, threads // 2)
    guarded_lag = min(lag_in_frames, 8)
    return ResourceGuardDecision(
        threads=guarded_threads,
        lag_in_frames=guarded_lag,
        throttled=True,
        reason="; ".join(reasons),
    )


def read_max_temperature_celsius(thermal_root: Path = DEFAULT_THERMAL_ROOT) -> float | None:
    """Read the highest CPU/board temperature in °C from ``/sys/class/thermal``."""
    if not thermal_root.is_dir():
        return None
    temps: list[float] = []
    for zone_temp in sorted(thermal_root.glob("thermal_zone*/temp")):
        try:
            raw = zone_temp.read_text(encoding="utf-8").strip()
            millideg = int(raw)
        except (OSError, ValueError):
            continue
        temps.append(millideg / 1000.0)
    return max(temps) if temps else None


def is_thermal_hot(
    threshold_celsius: int,
    thermal_root: Path = DEFAULT_THERMAL_ROOT,
) -> tuple[bool, float | None]:
    """Return ``(is_hot, current_temp_c)``; threshold <= 0 disables thermal pause."""
    if threshold_celsius <= 0:
        return False, None
    temp = read_max_temperature_celsius(thermal_root)
    if temp is None:
        return False, None
    return temp >= float(threshold_celsius), temp


def wait_for_thermal_cooldown(
    threshold_celsius: int,
    *,
    thermal_root: Path = DEFAULT_THERMAL_ROOT,
    poll_interval: float = 2.0,
    max_wait_seconds: float = 300.0,
    sleep_fn: Callable[[float], None] = time.sleep,
    on_pause: Callable[[float], None] | None = None,
) -> ThermalPauseResult:
    """Pause until temperature drops below ``threshold_celsius`` or timeout expires (NFR-05)."""
    hot, temp = is_thermal_hot(threshold_celsius, thermal_root=thermal_root)
    if not hot or temp is None:
        return ThermalPauseResult(paused=False, cooled=True, temperature_c=temp)

    if on_pause is not None:
        on_pause(temp)

    elapsed = 0.0
    while elapsed < max_wait_seconds:
        step = min(poll_interval, max_wait_seconds - elapsed)
        if step <= 0:
            break
        sleep_fn(step)
        elapsed += step
        hot, temp = is_thermal_hot(threshold_celsius, thermal_root=thermal_root)
        if not hot:
            return ThermalPauseResult(paused=True, cooled=True, temperature_c=temp)

    return ThermalPauseResult(paused=True, cooled=False, temperature_c=temp)
