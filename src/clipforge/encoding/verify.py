"""Post-encode clip verification (Phase 4, RULE-02, FR-OPT-01)."""

from __future__ import annotations

import math
import subprocess
from dataclasses import dataclass, replace
from pathlib import Path

from clipforge.core.constants import MAX_CLIP_SIZE_BYTES
from clipforge.probe.ffprobe import LOCAL_MEDIA_OPTIONS, FFprobeError, run_ffprobe
from clipforge.utils.subprocesses import run_bounded


@dataclass(frozen=True)
class ClipVerification:
    """Outcome of validating an encoded clip against constraints."""

    path: Path
    valid: bool
    size_bytes: int
    is_oversize: bool
    format_name: str | None
    video_codec: str | None
    audio_codec: str | None
    duration_seconds: float | None
    errors: list[str]
    timing_mismatch: bool = False
    width: int | None = None
    height: int | None = None


def _ebml_int(data: bytes, offset: int, *, size: bool = False) -> tuple[int, int]:
    first = data[offset]
    if not first:
        raise ValueError("invalid EBML integer")
    width = 9 - first.bit_length()
    end = offset + width
    if end > len(data):
        raise ValueError("truncated EBML integer")
    value = int.from_bytes(data[offset:end], "big")
    return (value ^ (1 << (width * 7)) if size else value), end


def _has_webm_header(path: Path) -> bool:
    try:
        with path.open("rb") as f:
            data = f.read(4096)
        header_id, offset = _ebml_int(data, 0)
        length, offset = _ebml_int(data, offset, size=True)
        end = offset + length
        if header_id != 0x1A45DFA3 or end > len(data):
            return False
        while offset < end:
            element_id, offset = _ebml_int(data, offset)
            length, offset = _ebml_int(data, offset, size=True)
            if offset + length > end:
                return False
            if element_id == 0x4282:
                return data[offset : offset + length] == b"webm"
            offset += length
    except (OSError, ValueError, IndexError):
        pass
    return False


def verify_clip(
    clip_path: Path,
    max_size_bytes: int = MAX_CLIP_SIZE_BYTES,
    expected_duration: float | None = None,
    expected_fps: float | None = None,
    expected_width: int | None = None,
    expected_height: int | None = None,
) -> ClipVerification:
    """Verify that an encoded clip exists, adheres to the size cap, and is valid WebM.

    Args:
        clip_path: Path to the generated clip file.
        max_size_bytes: Hard ceiling in bytes (default 4,194,304, RULE-02).
        expected_duration: Optional expected duration in seconds to check within tolerance.

    Returns:
        ClipVerification instance with check results and error details.
    """
    errors: list[str] = []

    if clip_path.is_symlink() or not clip_path.is_file():
        return ClipVerification(
            path=clip_path,
            valid=False,
            size_bytes=0,
            is_oversize=False,
            format_name=None,
            video_codec=None,
            audio_codec=None,
            duration_seconds=None,
            errors=["file does not exist on disk"],
        )

    size = clip_path.stat().st_size
    if size == 0:
        return ClipVerification(
            path=clip_path,
            valid=False,
            size_bytes=0,
            is_oversize=False,
            format_name=None,
            video_codec=None,
            audio_codec=None,
            duration_seconds=None,
            errors=["file is zero bytes"],
        )

    max_size_bytes = min(max_size_bytes, MAX_CLIP_SIZE_BYTES)
    is_oversize = size > max_size_bytes
    if is_oversize:
        errors.append(f"size {size:,} bytes exceeds hard cap {max_size_bytes:,} bytes")

    # Probe the clip container and streams
    format_name: str | None = None
    video_codec: str | None = None
    audio_codec: str | None = None
    duration_seconds: float | None = None
    width: int | None = None
    height: int | None = None
    timing_mismatch = False

    try:
        res = run_ffprobe(clip_path)
        format_name = res.format.get("format_name")
        if (
            not format_name
            or "webm" not in format_name.split(",")
            or not _has_webm_header(clip_path)
        ):
            errors.append(f"container is not WebM: '{format_name}'")

        dur_str = res.format.get("duration")
        if dur_str:
            try:
                duration_seconds = float(dur_str)
            except ValueError:
                duration_seconds = None

        has_video = False
        for s in res.streams:
            codec_type = s.get("codec_type")
            c_name = s.get("codec_name")
            if codec_type == "video":
                has_video = True
                video_codec = c_name
                if c_name != "vp9":
                    errors.append(f"video codec is not vp9: '{c_name}'")
                width = s.get("width")
                height = s.get("height")
            elif codec_type == "audio":
                audio_codec = c_name
                if c_name != "opus":
                    errors.append(f"audio codec is not opus: '{c_name}'")

        if not has_video:
            errors.append("no video stream found in clip")

        # Resolution verification (FR-OPT-12)
        if expected_width is not None and width != expected_width:
            errors.append(f"width {width} does not match expected {expected_width}")
        if expected_height is not None and height != expected_height:
            errors.append(f"height {height} does not match expected {expected_height}")

        # Timing verification (FR-SPL-08: within 1 frame tolerance)
        if expected_duration is not None and (
            duration_seconds is None or not math.isfinite(duration_seconds) or duration_seconds <= 0
        ):
            errors.append("clip has no valid duration")
        elif expected_duration is not None and duration_seconds is not None:
            fps = expected_fps or 30.0
            tolerance = (1.0 / fps) + 0.05
            if abs(duration_seconds - expected_duration) > tolerance:
                timing_mismatch = True
                errors.append(
                    f"duration {duration_seconds:.3f} s diverges from "
                    f"expected {expected_duration:.3f} s (> 1 frame tolerance)"
                )

    except FFprobeError as exc:
        errors.append(f"ffprobe failed to inspect clip: {exc.meaning}")

    valid = len(errors) == 0

    return ClipVerification(
        path=clip_path,
        valid=valid,
        size_bytes=size,
        is_oversize=is_oversize,
        format_name=format_name,
        video_codec=video_codec,
        audio_codec=audio_codec,
        duration_seconds=duration_seconds,
        errors=errors,
        timing_mismatch=timing_mismatch and len(errors) == 1,
        width=width,
        height=height,
    )


def deep_verify_clip(path: Path, max_size_bytes: int = MAX_CLIP_SIZE_BYTES) -> ClipVerification:
    """Verify headers and decode all video and audio streams with a deadline."""
    result = verify_clip(path, max_size_bytes=max_size_bytes)
    if not result.valid:
        return result
    argv = [
        "ffmpeg",
        "-nostdin",
        "-v",
        "error",
        "-xerror",
        *LOCAL_MEDIA_OPTIONS,
        "-i",
        str(path.absolute()),
        "-map",
        "0:v",
        "-map",
        "0:a?",
        "-f",
        "null",
        "-",
    ]
    try:
        decoded = run_bounded(argv, timeout=300, stdout_limit=0)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return replace(result, valid=False, errors=[f"decode failed: {exc}"])
    if decoded.returncode or decoded.stderr.strip():
        detail = decoded.stderr.decode(errors="replace").strip()[-2000:] or (
            f"exit code {decoded.returncode}"
        )
        return replace(result, valid=False, errors=[f"decode failed: {detail}"])
    return result
