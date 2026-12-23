"""Supervised FFmpeg process runner with watchdog and kill ladder (ARCHITECTURE.md 4.5, 12)."""

from __future__ import annotations

import math
import os
import signal
import subprocess
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from clipforge.core.errors import UsageError
from clipforge.encoding.progress import ProgressFrame, parse_progress_chunk
from clipforge.monitoring.sampler import process_ram_mb


@dataclass(frozen=True)
class EncodeResult:
    """Structured result of one supervised FFmpeg encode."""

    output_path: Path
    exit_code: int
    success: bool
    size_bytes: int
    duration_seconds: float
    stderr_tail: str
    is_timeout: bool = False
    last_progress: ProgressFrame | None = None
    peak_ram_mb: float = 0.0


def detect_vaapi_device(dri_dir: Path = Path("/dev/dri")) -> Path | None:
    """Return a usable VAAPI render node if FFmpeg supports ``vp9_vaapi``, else None."""
    candidates = sorted(dri_dir.glob("renderD*")) if dri_dir.is_dir() else []
    if not candidates:
        return None
    preferred = dri_dir / "renderD128"
    device = preferred if preferred in candidates else candidates[0]
    try:
        hw = subprocess.run(
            ["ffmpeg", "-hide_banner", "-hwaccels"],
            capture_output=True,
            text=True,
            check=False,
            shell=False,
        )
        enc = subprocess.run(
            ["ffmpeg", "-hide_banner", "-encoders"],
            capture_output=True,
            text=True,
            check=False,
            shell=False,
        )
    except OSError:
        return None
    if hw.returncode != 0 or enc.returncode != 0:
        return None
    if "vaapi" not in hw.stdout or "vp9_vaapi" not in enc.stdout:
        return None
    return device


def _extract_stderr_tail(raw_stderr: str, max_lines: int = 50, max_chars: int = 4096) -> str:
    """Keep bounded tail of stderr output for error classification."""
    if not raw_stderr:
        return ""
    lines = raw_stderr.strip().splitlines()
    tail_lines = lines[-max_lines:] if len(lines) > max_lines else lines
    tail_text = "\n".join(tail_lines)
    if len(tail_text) > max_chars:
        return tail_text[-max_chars:]
    return tail_text


def _kill_process_group(proc: subprocess.Popen[str], sig: int) -> None:
    """Send signal to entire process group or fall back to process."""
    try:
        os.killpg(os.getpgid(proc.pid), sig)
    except (ProcessLookupError, OSError, AttributeError):
        try:
            if sig == signal.SIGKILL:
                proc.kill()
            else:
                proc.terminate()
        except (ProcessLookupError, OSError):
            pass


def run_encode(
    cmd: list[str],
    output_part_path: Path,
    clip_duration_seconds: float = 10.0,
    timeout_factor: float = 20.0,
    timeout: float | None = None,
    max_ram_mb: int | None = None,
    on_progress: Callable[[ProgressFrame], None] | None = None,
    is_analysis_pass: bool = False,
) -> EncodeResult:
    """Execute FFmpeg command under watchdog supervision with kill ladder.

    Args:
        cmd: FFmpeg command argument list.
        output_part_path: Path to target .part output file.
        clip_duration_seconds: Duration of clip being encoded.
        timeout_factor: Factor for watchdog timeout = max(60s, duration * factor).
        timeout: Explicit stall timeout in seconds. A pass has at most triple the stall
            timeout in wall-clock time, capped at one hour.
        max_ram_mb: Stop a running encoder when its sampled RSS exceeds this limit.
        on_progress: Optional callback invoked whenever a progress frame is parsed.
        is_analysis_pass: If True, command writes to null and does not produce output_part_path.

    Returns:
        Structured EncodeResult. If encode fails or times out, output .part file is removed.
    """
    effective_timeout = (
        timeout if timeout is not None else max(60.0, clip_duration_seconds * timeout_factor)
    )
    if not math.isfinite(effective_timeout) or effective_timeout <= 0:
        raise UsageError(what="encode timeout must be finite and positive")

    # Ensure parent directory for .part file exists
    if not is_analysis_pass:
        output_part_path.parent.mkdir(parents=True, exist_ok=True)

    start_time = time.monotonic()
    deadline = start_time + min(3 * effective_timeout, 3600.0)
    is_timeout = False
    last_progress: ProgressFrame | None = None
    stderr_chunks: deque[str] = deque(maxlen=4)

    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
        start_new_session=True,
    )

    def _read_stdout() -> None:
        nonlocal last_progress
        stdout = proc.stdout
        if stdout is None:
            return
        chunk: deque[str] = deque(maxlen=32)
        continued = False
        for line in iter(lambda: stdout.readline(512), ""):
            if continued or not line.endswith("\n"):
                continued = not line.endswith("\n")
                chunk.clear()
                continue
            chunk.append(line)
            if line.rstrip() in ("progress=continue", "progress=end"):
                frame = parse_progress_chunk(list(chunk))
                if frame:
                    last_progress = frame
                    stall.tick()
                    if on_progress:
                        on_progress(frame)
                chunk.clear()

    def _read_stderr() -> None:
        if proc.stderr is None:
            return
        stderr = proc.stderr
        for chunk in iter(lambda: stderr.read(4096), ""):
            stderr_chunks.append(chunk)

    t_out = threading.Thread(target=_read_stdout, daemon=True)
    t_err = threading.Thread(target=_read_stderr, daemon=True)
    from clipforge.manager.watchdog import ProgressWatchdog

    stall = ProgressWatchdog(stall_seconds=effective_timeout)
    t_out.start()
    t_err.start()
    peak_ram_mb = 0.0
    memory_limited = False
    try:
        # Poll for completion instead of blocking: tick the watchdog whenever
        # a progress frame arrives, and treat a stall as a timeout so a dead
        # FFmpeg does not hang the whole job (FR-FT-07 / FR-FT-08).
        while True:
            rss_mb = process_ram_mb(proc.pid)
            if rss_mb is not None and rss_mb > peak_ram_mb:
                peak_ram_mb = rss_mb
            if proc.poll() is not None:
                break
            memory_limited = max_ram_mb is not None and rss_mb is not None and rss_mb > max_ram_mb
            if memory_limited or time.monotonic() >= deadline or stall.is_stalled():
                is_timeout = not memory_limited
                _kill_process_group(proc, signal.SIGTERM)
                try:
                    proc.wait(timeout=5.0)
                except subprocess.TimeoutExpired:
                    _kill_process_group(proc, signal.SIGKILL)
                    proc.wait()
                break
            time.sleep(0.2)
    except KeyboardInterrupt:
        # Graceful interrupt (Phase 9): kill the FFmpeg process group so a
        # Ctrl+C doesn't orphan an encode, then re-raise for the caller.
        _kill_process_group(proc, signal.SIGTERM)
        try:
            proc.wait(timeout=5.0)
        except subprocess.TimeoutExpired:
            _kill_process_group(proc, signal.SIGKILL)
            proc.wait()
        raise

    t_out.join(timeout=1.0)
    t_err.join(timeout=1.0)

    duration = time.monotonic() - start_time
    raw_stderr = "".join(stderr_chunks)
    stderr_tail = _extract_stderr_tail(raw_stderr)
    exit_code = proc.returncode if proc.returncode is not None else -1
    if memory_limited:
        stderr_tail = f"FFmpeg memory limit exceeded ({max_ram_mb} MiB)"
        exit_code = 1

    # Check output file status
    if is_analysis_pass:
        size_bytes = 0
        success = (exit_code == 0) and not is_timeout
    else:
        file_exists = output_part_path.exists()
        size_bytes = output_part_path.stat().st_size if file_exists else 0
        success = (exit_code == 0) and not is_timeout and file_exists and (size_bytes > 0)

        # Clean up .part file on any failure (ARCHITECTURE.md 4.5)
        if not success and file_exists:
            output_part_path.unlink(missing_ok=True)
            size_bytes = 0

    return EncodeResult(
        output_path=output_part_path,
        exit_code=exit_code,
        success=success,
        size_bytes=size_bytes,
        duration_seconds=duration,
        stderr_tail=stderr_tail,
        is_timeout=is_timeout,
        last_progress=last_progress,
        peak_ram_mb=round(peak_ram_mb, 2),
    )
