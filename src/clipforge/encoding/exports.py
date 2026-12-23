"""Animated exports from verified saved clips or their recorded original media."""

from __future__ import annotations

import json
import math
import subprocess
import tempfile
import threading
from collections.abc import Callable
from fractions import Fraction
from pathlib import Path
from typing import Any

from PIL import Image

from clipforge.core.errors import ClipForgeError
from clipforge.manager.locks import JobLock
from clipforge.probe.ffprobe import LOCAL_MEDIA_OPTIONS, run_ffprobe
from clipforge.probe.metadata import normalize
from clipforge.storage.manifest import manifest_clips, read_manifest
from clipforge.utils.atomic import atomic_publish, atomic_write_json
from clipforge.utils.hashing import fingerprint, fingerprints_match, sha256_file

GIF_WIDTH = 960
STICKER_QUALITY_FLOOR = 60
STICKER_MAX_BYTES = 512_000


class ExportStopped(Exception):
    """The user stopped conversion."""


def run_command(args: list[str], stop: threading.Event) -> bytes:
    if stop.is_set():
        raise ExportStopped()
    with tempfile.TemporaryFile() as errors:
        process = subprocess.Popen(args, stdout=errors, stderr=errors, stdin=subprocess.DEVNULL)
        try:
            while process.poll() is None:
                if stop.wait(0.1):
                    raise ExportStopped()
            size = errors.seek(0, 2)
            errors.seek(max(0, size - 12000))
            output = errors.read()
            if process.returncode:
                raise ValueError(output.decode(errors="replace"))
            return output
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()


def sticker_supported() -> bool:
    try:
        return b"libwebp_anim" in run_command(
            ["ffmpeg", "-hide_banner", "-encoders"], threading.Event()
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
        elif not row.get("sha256") or sha256_file(path) != row["sha256"]:
            error = "Changed file or missing verification hash"
        result.append(dict(row, index=index, file=path, availability=error or "Available"))
    return result


def original_source(folder: Path) -> Path:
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
    before = _source_stat(source)
    if not fingerprints_match(stored, fingerprint(source)) or _source_stat(source) != before:
        raise ValueError("Original video has changed; select Saved clip.")
    return source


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
    size = path.stat().st_size
    if kind == "sticker" and size > STICKER_MAX_BYTES:
        raise ValueError("Sticker exceeds 500 KB; choose a shorter range.")
    total_ms = 0
    with Image.open(path, formats=["WEBP" if kind == "sticker" else "GIF"]) as image:
        width, height = image.size
        if kind == "sticker" and (width, height) != (512, 512):
            raise ValueError("Sticker must be 512 x 512")
        frames = getattr(image, "n_frames", 1)
        if frames < 2 or image.info.get("loop") != 0:
            raise ValueError("Output must contain at least two frames and loop forever.")
        for index in range(frames):
            if stop is not None and stop.is_set():
                raise ExportStopped()
            image.seek(index)
            image.load()
            delay = int(image.info.get("duration", 0))
            if delay < 8:
                raise ValueError("Invalid frame duration")
            total_ms += delay
    if kind == "sticker" and total_ms > 10_000:
        raise ValueError("Sticker exceeds ten seconds")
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


def read_results(folder: Path) -> dict[str, Any]:
    path = folder / "exports.json"
    if path.is_symlink():
        raise ValueError("Unsafe export history")
    if not path.exists():
        return {}
    if not path.is_file() or path.stat().st_size > 8 * 1024 * 1024:
        raise ValueError("Unsafe export history")
    data = json.loads(path.read_text())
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
                record.update(convert(folder, request, stop))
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
    if not record.get("kept"):
        details.append("Original (HQ)" if record.get("source_mode") == "original" else "Saved clip")
        if "quality" in record:
            details.append(f"WebP Q{record['quality']}")
        if record.get("optimized_palette"):
            details.append("Optimized palette")
    return " · ".join([title, status, path.name, *details]) + f"\n{path}"


def _source_stat(source: Path) -> tuple[int, int, int, int, int]:
    stat = source.stat(follow_symlinks=False)
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def convert(folder: Path, request: dict[str, Any], stop: threading.Event) -> dict[str, Any]:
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
        source = original_source(folder)
        if request.get("source_path", str(source)) != str(source):
            raise ValueError("Recorded original path changed. Review the export again.")
        seek_us += row["start_us"]
    source_stat = _source_stat(source)
    width = request.get("width", GIF_WIDTH)
    if type(width) is not int or not 64 <= width <= 1920:
        raise ValueError("GIF width must be between 64 and 1920")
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
        return {"path": str(target), "kept": True, **validate_animation(target, kind, None, stop)}
    if policy == "copy":
        number = 1
        base = target
        while target.exists() or target.is_symlink():
            target = base.with_stem(f"{base.stem}_{number}")
            number += 1
    try:
        video = normalize(run_ffprobe(source), source).primary_video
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
        [(15, 90), (12, 85), (10, 80), (8, 75), (8, floor)] if kind == "sticker" else [(20, 0)]
    )
    attempts = dict.fromkeys(
        (int(seconds * min(fps, source_fps or fps)), max(quality, floor) if quality else 0)
        for fps, quality in attempt_settings
    )
    if next(iter(attempts))[0] < 2:
        raise ValueError("Choose a longer range containing at least two frames.")
    with tempfile.TemporaryDirectory(prefix=".export-", dir=directory) as temp:
        candidate = Path(temp) / target.name
        for frames, quality in attempts:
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
                dims = f"w='max(1,trunc(min({width},min(iw,iw*{sar}))))':h='max(1,round(ow/{dar}))'"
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
            encode = ["-an", "-sn", "-dn", "-frames:v", str(frames), "-loop", "0"]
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
            if kind == "sticker" and candidate.stat().st_size > STICKER_MAX_BYTES:
                continue
            details = validate_animation(candidate, kind, float(seconds), stop)
            if _source_stat(source) != source_stat or (
                source_mode == "original" and original_source(folder) != source
            ):
                raise ValueError("Source changed during export. Review the export again.")
            if stop.is_set():
                raise ExportStopped()
            atomic_publish(candidate, target, replace=policy == "replace")
            return {
                "path": str(target),
                "source_mode": source_mode,
                **({"quality": quality} if kind == "sticker" else {"optimized_palette": True}),
                **details,
            }
    raise ValueError(
        f"Cannot fit sticker into 500 KB at quality {floor} or higher. Choose a shorter range."
    )
