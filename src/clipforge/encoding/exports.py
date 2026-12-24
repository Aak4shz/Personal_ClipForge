"""Animated exports from verified saved clips or their recorded original media."""

from __future__ import annotations

import io
import math
import os
import subprocess
import tempfile
import threading
from collections.abc import Callable
from fractions import Fraction
from pathlib import Path
from typing import Any

from PIL import Image

from clipforge.core.constants import MAX_CLIP_SIZE_BYTES
from clipforge.core.errors import ClipForgeError
from clipforge.manager.locks import JobLock
from clipforge.probe.ffprobe import LOCAL_MEDIA_OPTIONS, run_ffprobe
from clipforge.probe.metadata import normalize
from clipforge.storage.job_metadata import read_bounded_json
from clipforge.storage.manifest import manifest_clips, read_manifest
from clipforge.utils.atomic import atomic_publish, atomic_write_json
from clipforge.utils.hashing import sha256_file, source_matches, source_version
from clipforge.utils.paths import open_regular_file
from clipforge.utils.subprocesses import CommandStopped, run_bounded

GIF_WIDTH = 960
GIF_DEFAULT_MAX_MIB = 8
GIF_MIN_ADAPTIVE_WIDTH = 320
STICKER_QUALITY_FLOOR = 60
STICKER_MAX_BYTES = 512_000
GIF_MAX_BYTES = 256 * 1024 * 1024
GIF_MAX_HEIGHT = 4320
GIF_MAX_FRAMES = 72_000


class ExportStopped(Exception):
    """The user stopped conversion."""


def run_command(args: list[str], stop: threading.Event, *, timeout: float = 600) -> bytes:
    try:
        result = run_bounded(args, timeout=timeout, stop=stop, stdout_limit=256 * 1024)
    except CommandStopped:
        raise ExportStopped() from None
    except subprocess.TimeoutExpired as error:
        raise ValueError(f"Media operation exceeded its {timeout:g}-second time limit.") from error
    if result.returncode:
        raise ValueError(result.stderr[-12000:].decode(errors="replace"))
    return result.stdout


def sticker_supported() -> bool:
    try:
        return b"libwebp_anim" in run_command(
            ["ffmpeg", "-hide_banner", "-encoders"], threading.Event(), timeout=10
        )
    except (OSError, ValueError):
        return False


def load_clips(folder: Path, only: int | None = None) -> list[dict[str, Any]]:
    rows = manifest_clips(read_manifest(folder))
    result = []
    for index, row in rows.items():
        if only is not None and index != only:
            continue
        name = Path(str(row.get("path") or row.get("output_path") or "")).name
        path = folder / name
        error = ""
        if row.get("state") != "COMPLETED":
            error = "Not a completed clip"
        elif not name or path.is_symlink() or not path.is_file():
            error = "Missing or unsafe file"
        elif not 0 < path.stat().st_size <= MAX_CLIP_SIZE_BYTES:
            error = "Saved clip exceeds the size limit or is empty"
        elif not row.get("sha256") or sha256_file(path) != row["sha256"]:
            error = "Changed file or missing verification hash"
        result.append(dict(row, index=index, file=path, availability=error or "Available"))
    return result


def original_source(folder: Path) -> tuple[Path, tuple[int, int, int, int, int]]:
    """Resolve the recorded original only on an explicitly requested export."""
    manifest = read_manifest(folder) or {}
    raw = manifest.get("input_path")
    snapshot = manifest.get("config_snapshot")
    stored = snapshot.get("input_fingerprint") if isinstance(snapshot, dict) else None
    if not isinstance(raw, str) or not stored:
        raise ValueError("Original source identity is unavailable; select Saved clip.")
    source = Path(raw)
    if not source.is_absolute() or not source.is_file() or source.resolve() != source:
        raise ValueError("Original video is missing or unsafe; select Saved clip.")
    before = source_version(source)
    if not source_matches(source, stored) or source_version(source) != before:
        raise ValueError("Original video has changed; select Saved clip.")
    return source, before


def validate_range(duration: float, start: float, end: float, kind: str) -> None:
    if (
        not all(math.isfinite(v) for v in (duration, start, end))
        or not 0 <= start < end <= duration
    ):
        raise ValueError("Choose a range within the clip, with end after start.")
    if kind == "sticker" and end - start > 10:
        raise ValueError("Choose a sticker portion of at most 10 seconds.")


def validate_animation(
    path: Path, kind: str, expected: float | None, stop: threading.Event | None = None
) -> dict[str, Any]:
    is_sticker = kind == "sticker"
    limit = STICKER_MAX_BYTES if is_sticker else GIF_MAX_BYTES
    oversize = (
        "Sticker exceeds 500 KB; choose a shorter range."
        if is_sticker
        else "GIF exceeds 256 MiB; choose a shorter range."
    )
    total_ms = 0
    frames = 0
    with open_regular_file(path) as file:
        size = os.fstat(file.fileno()).st_size
        if size > limit:
            raise ValueError(oversize)
        webp = file.read(limit + 1) if is_sticker else b""
        if len(webp) > limit:
            raise ValueError(oversize)
        with Image.open(
            io.BytesIO(webp) if is_sticker else file, formats=["WEBP" if is_sticker else "GIF"]
        ) as image:
            width, height = image.size
            while True:
                if stop is not None and stop.is_set():
                    raise ExportStopped()
                try:
                    image.seek(frames)
                except EOFError:
                    break
                if is_sticker and image.size != (512, 512):
                    raise ValueError("Sticker must be 512 x 512")
                if not is_sticker and (
                    image.width > 1920 or image.height > GIF_MAX_HEIGHT or frames >= GIF_MAX_FRAMES
                ):
                    raise ValueError("GIF exceeds the frame or canvas limit.")
                image.load()
                delay = int(image.info.get("duration", 0))
                if delay < 8:
                    raise ValueError("Invalid frame duration")
                frames += 1
                total_ms += delay
                if is_sticker and total_ms > 10_000:
                    raise ValueError("Sticker exceeds ten seconds")
            if frames < 2 or image.info.get("loop") != 0:
                raise ValueError("Output must contain at least two frames and loop forever.")
    total = total_ms / 1000
    if expected is not None and abs(total - expected) > 0.02:
        raise ValueError("Decoded duration differs from selected range")
    return {
        "size_bytes": size,
        "duration": total,
        "frames": frames,
        "fps": frames / total,
        "width_px": width,
        "height_px": height,
    }


def gif_size_limit(value: Any) -> int:
    """Convert a requested GIF limit in MiB to bytes; zero keeps the safety cap."""
    if type(value) is not int or not 0 <= value <= GIF_MAX_BYTES // (1024 * 1024):
        raise ValueError("GIF maximum size must be 0-256 MiB (0 = HQ).")
    return value * 1024 * 1024 if value else GIF_MAX_BYTES


def read_results(folder: Path) -> dict[str, Any]:
    path = folder / "exports.json"
    try:
        data = read_bounded_json(path, 8 * 1024 * 1024)
    except FileNotFoundError:
        return {}
    except (OSError, RecursionError, ValueError) as error:
        raise ValueError(f"Unsafe export history: {error}") from error
    if not isinstance(data, dict) or any(not isinstance(v, dict) for v in data.values()):
        raise ValueError("Invalid export history")
    for key, record in data.items():
        try:
            index, kind = record["index"], record["kind"]
            if type(index) is not int or index < 1 or kind not in {"gif", "sticker"}:
                raise ValueError("invalid identity")
            if key != f"{index}:{kind}":
                raise ValueError("mismatched identity")
            start, end = float(record["start"]), float(record["end"])
            validate_range(end, start, end, kind)
            if kind == "gif" and "gif_max_mib" in record:
                gif_size_limit(record["gif_max_mib"])
            if record.get("source_mode", "saved") not in {"saved", "original"}:
                raise ValueError("invalid source mode")
            if record.get("state") not in {"pending", "stopped", "failed", "complete"}:
                raise ValueError("invalid state")
            if record["state"] == "complete":
                if not isinstance(record["path"], str) or not record["path"]:
                    raise ValueError("invalid output path")
                if not math.isfinite(record["duration"]) or record["duration"] <= 0:
                    raise ValueError("invalid output duration")
                if type(record["size_bytes"]) is not int or record["size_bytes"] <= 0:
                    raise ValueError("invalid output size")
                if "fps" in record and (not math.isfinite(record["fps"]) or record["fps"] <= 0):
                    raise ValueError("invalid output frame rate")
        except (KeyError, TypeError, ValueError) as error:
            raise ValueError(f"Invalid export history record {key}: {error}") from error
    return data


def export_batch(
    folder: Path,
    requests: list[dict[str, Any]],
    stop: threading.Event,
    report: Callable[[str], None],
) -> None:
    with JobLock(folder):
        results = read_results(folder)
        # Persist every pending item so a crash or Stop leaves a retryable queue.
        for request in requests:
            key = f"{request['index']}:{request['kind']}"
            results[key] = {
                field: request[field]
                for field in (
                    "index",
                    "kind",
                    "start",
                    "end",
                    "width",
                    "policy",
                    "source_mode",
                    "source_path",
                    "quality_floor",
                    "gif_max_mib",
                )
                if field in request
            }
            results[key]["state"] = "pending"
        atomic_write_json(folder / "exports.json", results)
        for request in requests:
            key = f"{request['index']}:{request['kind']}"
            record = results[key]
            try:
                if stop.is_set():
                    raise ExportStopped()
                report(f"Converting clip {request['index']} to {request['kind']}…")
                record.update(convert(folder, request, stop, report=report))
                record["state"] = "complete"
            except ExportStopped:
                record.update(state="stopped", error="Stopped; retry when ready")
            except (
                ClipForgeError,
                OSError,
                ValueError,
                KeyError,
                TypeError,
                EOFError,
                Image.DecompressionBombError,
            ) as error:
                record.update(state="failed", error=str(error))
            atomic_write_json(folder / "exports.json", results)
            report(result_text(record))
            if stop.is_set():
                break


def result_text(record: dict[str, Any]) -> str:
    title = f"Clip {record['index']} · {record['kind'].upper()}"
    if record["state"] != "complete":
        return f"{title} · {record['state']} · {record.get('error', 'Ready to retry')}"
    path = Path(record["path"])
    status = "kept" if record.get("kept") else "saved"
    details = [f"{record['duration']:g}s", f"{record['size_bytes']:,} bytes"]
    if "width_px" in record and "height_px" in record:
        details.append(f"{record['width_px']}x{record['height_px']}")
    if "fps" in record:
        details.append(f"{record['fps']:.2f} FPS")
    if record["kind"] == "gif" and record.get("gif_max_mib"):
        details.append(f"Max {record['gif_max_mib']} MiB")
    if not record.get("kept"):
        details.append("Original (HQ)" if record.get("source_mode") == "original" else "Saved clip")
        if "quality" in record:
            details.append(f"WebP Q{record['quality']}")
        if record.get("optimized_palette"):
            details.append("Optimized palette")
    return " · ".join([title, status, path.name, *details]) + f"\n{path}"


def convert(
    folder: Path,
    request: dict[str, Any],
    stop: threading.Event,
    *,
    report: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    if stop.is_set():
        raise ExportStopped()
    folder = folder.resolve()
    index, kind = request["index"], request["kind"]
    if type(index) is not int or kind not in {"gif", "sticker"}:
        raise ValueError("Invalid export selection")
    row = next((r for r in load_clips(folder, only=index) if r["index"] == index), None)
    if row is None or row["availability"] != "Available":
        raise ValueError("Clip is unavailable or changed")
    start, end = float(request["start"]), float(request["end"])
    validate_range(row["duration_us"] / 1e6, start, end, kind)
    source_mode = request.get("source_mode", "saved")
    if source_mode not in {"saved", "original"}:
        raise ValueError("Invalid export source mode")
    source = row["file"]
    seek_us = round(start * 1_000_000)
    duration_us = round(end * 1_000_000) - seek_us
    if source_mode == "original":
        source, checked_source = original_source(folder)
        if request.get("source_path", str(source)) != str(source):
            raise ValueError("Recorded original path changed. Review the export again.")
        seek_us += row["start_us"]
    else:
        checked_source = source_version(source)
    width = request.get("width", GIF_WIDTH)
    if type(width) is not int or not 64 <= width <= 1920:
        raise ValueError("GIF width must be between 64 and 1920")
    gif_max_mib = request.get("gif_max_mib", GIF_DEFAULT_MAX_MIB) if kind == "gif" else 0
    gif_limit = gif_size_limit(gif_max_mib)
    floor = request.get("quality_floor", STICKER_QUALITY_FLOOR)
    if kind == "sticker" and (type(floor) is not int or not 1 <= floor <= 90):
        raise ValueError("Sticker quality floor must be between 1 and 90")
    policy = request.get("policy", "keep")
    if policy not in {"keep", "replace", "copy"}:
        raise ValueError("Invalid existing-file choice")
    directory = folder / ("gifs" if kind == "gif" else "stickers")
    if directory.is_symlink():
        raise ValueError("Export directory must not be a symlink")
    directory.mkdir(exist_ok=True)
    target = directory / f"{row['file'].stem}.{'gif' if kind == 'gif' else 'webp'}"
    if target.is_symlink():
        raise ValueError("Export target must not be a symlink")
    if target.exists() and policy != "copy" and not target.is_file():
        raise ValueError("Existing export must be a regular file")
    if target.exists() and policy == "keep":
        details = validate_animation(target, kind, None, stop)
        if kind == "gif" and details["size_bytes"] > gif_limit:
            raise ValueError("Existing GIF exceeds the selected limit. Choose Copy or Replace.")
        return {
            "path": str(target),
            "kept": True,
            **({"gif_max_mib": gif_max_mib} if kind == "gif" else {}),
            **details,
        }
    if policy == "copy":
        number = 1
        base = target
        while target.exists() or target.is_symlink():
            target = base.with_stem(f"{base.stem}_{number}")
            number += 1
    recorded_input = (read_manifest(folder) or {}).get("input_path")
    if isinstance(recorded_input, str) and target.resolve() == Path(recorded_input).resolve():
        raise ValueError("The export destination is the original video. Choose Copy.")
    try:
        video = normalize(run_ffprobe(source, stop=stop), source).primary_video
    except CommandStopped:
        raise ExportStopped() from None
    except ClipForgeError as error:
        raise ValueError(str(error)) from error
    if video is None:
        raise ValueError("Export source contains no video.")
    source_fps = video.avg_frame_rate or video.r_frame_rate
    seconds = Fraction(duration_us, 1_000_000)
    args = [
        "ffmpeg",
        "-v",
        "error",
        "-nostdin",
        "-xerror",
        "-y",
        "-filter_threads",
        "1",
        "-filter_complex_threads",
        "1",
    ]
    input_args = [
        "-ss",
        f"{seek_us / 1e6:.6f}",
        "-threads",
        "2",
        *LOCAL_MEDIA_OPTIONS,
        "-i",
        str(source),
    ]
    attempt_settings = (
        [(15, 90), (12, 85), (10, 80), (8, 75), (8, floor)]
        if kind == "sticker"
        else [(fps, 0) for fps in ((20, 15, 12, 10, 8, 6) if gif_max_mib else (20,))]
    )
    attempts = [
        (int(seconds * min(fps, source_fps or fps)), max(quality, floor) if quality else 0)
        for fps, quality in attempt_settings
    ]
    if kind == "sticker":
        attempts = list(dict.fromkeys(attempts))
    if attempts[0][0] < 2:
        raise ValueError("Choose a longer range containing at least two frames.")
    with tempfile.TemporaryDirectory(prefix=".export-", dir=directory) as temp:
        candidate = Path(temp) / target.name
        gif_width = width
        for attempt, (frames, quality) in enumerate(attempts):
            if frames < 2:
                continue
            fps = Fraction(frames) / seconds
            graph = (
                f"trim=start=0:end={float(seconds):.6f},fps={fps}:start_time=0:eof_action=pass,"
                f"trim=end_frame={frames}"
            )
            sar = "if(gt(sar,0),sar,1)"
            dar = f"(iw*{sar}/ih)"
            if kind == "gif":
                if report is not None:
                    report(
                        f"GIF attempt {attempt + 1}/{len(attempts)}: "
                        f"up to {gif_width}px, {float(fps):.2f} FPS"
                    )
                limit = f"min({gif_width},{GIF_MAX_HEIGHT}*{dar})"
                dims = f"w='max(1,trunc(min({limit},min(iw,iw*{sar}))))':h='max(1,round(ow/{dar}))'"
            else:
                dims = f"w='max(1,round(512*min(1,{dar})))':h='max(1,round(512/max(1,{dar})))'"
            graph += f",scale={dims}:flags=lanczos+accurate_rnd+full_chroma_int,setsar=1"
            if video.color_transfer in {"smpte2084", "arib-std-b67"}:
                graph += (
                    ",zscale=transfer=linear:matrix=gbr:range=full:npl=100,format=gbrpf32le,"
                    "tonemap=mobius,zscale=primaries=bt709:transfer=iec61966-2-1:"
                    "matrix=gbr:range=full,format=gbrp"
                )
            graph += ",format=bgra"
            encode = [
                "-an",
                "-sn",
                "-dn",
                "-map_metadata",
                "-1",
                "-map_metadata:s",
                "-1",
                "-map_chapters",
                "-1",
                "-frames:v",
                str(frames),
                "-loop",
                "0",
            ]
            if kind == "gif":
                # A split/palette graph queues video until it has seen the entire range.
                palette = str(Path(temp) / "palette.png")
                run_command(
                    [
                        *args,
                        *input_args,
                        "-map",
                        "0:v:0",
                        "-an",
                        "-vf",
                        f"{graph},palettegen",
                        "-frames:v",
                        "1",
                        "-threads",
                        "1",
                        "-update",
                        "1",
                        palette,
                    ],
                    stop,
                )
                encode_args = [
                    *args,
                    *input_args,
                    "-protocol_whitelist",
                    "file",
                    "-i",
                    palette,
                    "-filter_complex",
                    f"[0:v:0]{graph}[video];[video][1:v:0]"
                    "paletteuse=dither=sierra2_4a:diff_mode=rectangle[out]",
                    "-map",
                    "[out]",
                    "-fs",
                    str(GIF_MAX_BYTES),
                ]
            else:
                graph += ",pad=512:512:(ow-iw)/2:(oh-ih)/2:color=0x00000000"
                encode_args = [
                    *args,
                    *input_args,
                    "-map",
                    "0:v:0",
                    "-vf",
                    graph,
                    "-c:v",
                    "libwebp_anim",
                    "-compression_level",
                    "4",
                    "-quality",
                    str(quality),
                ]
            run_command([*encode_args, *encode, "-threads", "1", str(candidate)], stop)
            size = candidate.stat().st_size
            if kind == "sticker" and size > STICKER_MAX_BYTES:
                continue
            if kind == "gif" and size > gif_limit:
                if not gif_max_mib or attempt + 1 >= len(attempts):
                    break
                next_frames = attempts[attempt + 1][0]
                if next_frames < 2:
                    break
                # The generated header gives the actual width (source may be smaller).
                with Image.open(candidate, formats=["GIF"]) as generated:
                    actual_width = generated.width
                min_width = min(actual_width, GIF_MIN_ADAPTIVE_WIDTH)
                ratio = 0.90 * gif_limit / size * frames / next_frames
                gif_width = max(min_width, min(actual_width, int(actual_width * math.sqrt(ratio))))
                if report is not None:
                    report(f"GIF {size:,} bytes exceeds target; optimizing next attempt.")
                continue
            details = validate_animation(candidate, kind, float(seconds), stop)
            if kind == "gif" and details["size_bytes"] > gif_limit:
                raise ValueError("Validated GIF exceeds selected size limit.")
            if source_version(source) != checked_source:
                raise ValueError("Source changed during export. Review the export again.")
            if stop.is_set():
                raise ExportStopped()
            atomic_publish(candidate, target, replace=policy == "replace")
            return {
                "path": str(target),
                "source_mode": source_mode,
                **(
                    {"quality": quality}
                    if kind == "sticker"
                    else {"optimized_palette": True, "gif_max_mib": gif_max_mib}
                ),
                **details,
            }
    if kind == "gif":
        raise ValueError(
            f"Cannot fit GIF into {gif_limit // (1024 * 1024)} MiB "
            "at the balanced settings. Choose a shorter range or higher size limit."
        )
    raise ValueError(
        f"Cannot fit sticker into 500 KB at quality {floor} or higher. Choose a shorter range."
    )
