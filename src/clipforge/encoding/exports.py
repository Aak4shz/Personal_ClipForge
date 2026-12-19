"""Conversion of verified saved clips, independent of split job counters."""

from __future__ import annotations

import json
import math
import subprocess
import tempfile
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from PIL import Image

from clipforge.manager.locks import JobLock
from clipforge.storage.manifest import manifest_clips, read_manifest
from clipforge.utils.atomic import atomic_publish, atomic_write_json
from clipforge.utils.hashing import sha256_file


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
            errors.seek(0)
            output = errors.read()[-12000:]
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


def validate_range(duration: float, start: float, end: float, kind: str) -> None:
    if (
        not all(math.isfinite(v) for v in (duration, start, end))
        or not 0 <= start < end <= duration
    ):
        raise ValueError("Choose a range within the clip, with end after start.")
    if kind == "sticker" and end - start > 10:
        raise ValueError("Choose a sticker portion of at most 10 seconds.")


def validate_animation(path: Path, kind: str, expected: float | None) -> dict[str, Any]:
    size = path.stat().st_size
    if kind == "sticker" and size > 512_000:
        raise ValueError("Sticker exceeds 500 KB; choose a shorter range.")
    total_ms = 0
    with Image.open(path) as image:
        if image.format != ("WEBP" if kind == "sticker" else "GIF"):
            raise ValueError("Unexpected animation format")
        frames = getattr(image, "n_frames", 1)
        if frames < 2 or image.info.get("loop") != 0:
            raise ValueError("Output must contain at least two frames and loop forever.")
        for index in range(frames):
            image.seek(index)
            image.load()
            delay = int(image.info.get("duration", 0))
            if delay < 8:
                raise ValueError("Invalid frame duration")
            if kind == "sticker" and image.size != (512, 512):
                raise ValueError("Sticker must be 512 x 512")
            total_ms += delay
    if kind == "sticker" and total_ms > 10_000:
        raise ValueError("Sticker exceeds ten seconds")
    total = total_ms / 1000
    if expected is not None and abs(total - expected) > 0.25:
        raise ValueError("Decoded duration differs from selected range")
    return {"size_bytes": size, "duration": total, "frames": frames}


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
            if record.get("state") not in {"pending", "stopped", "failed", "complete"}:
                raise ValueError("invalid state")
            if record["state"] == "complete":
                if not isinstance(record["path"], str) or not record["path"]:
                    raise ValueError("invalid output path")
                if not math.isfinite(record["duration"]) or record["duration"] <= 0:
                    raise ValueError("invalid output duration")
                if type(record["size_bytes"]) is not int or record["size_bytes"] <= 0:
                    raise ValueError("invalid output size")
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
                for field in ("index", "kind", "start", "end", "width", "policy")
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
            except (OSError, ValueError, KeyError, TypeError) as error:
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
    return (
        f"{title} · {status} · {path.name} · {record['duration']:g}s · "
        f"{record['size_bytes']:,} bytes\n{path}"
    )


def convert(folder: Path, request: dict[str, Any], stop: threading.Event) -> dict[str, Any]:
    index, kind = request["index"], request["kind"]
    if type(index) is not int or kind not in {"gif", "sticker"}:
        raise ValueError("Invalid export selection")
    row = next((r for r in load_clips(folder, only=index) if r["index"] == index), None)
    if row is None or row["availability"] != "Available":
        raise ValueError("Clip is unavailable or changed")
    start, end = float(request["start"]), float(request["end"])
    validate_range(row["duration_us"] / 1e6, start, end, kind)
    width = request.get("width", 480)
    if type(width) is not int or not 64 <= width <= 1920:
        raise ValueError("GIF width must be between 64 and 1920")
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
    if target.exists() and policy == "keep":
        if not target.is_file():
            raise ValueError("Existing export must be a regular file")
        return {"path": str(target), "kept": True, **validate_animation(target, kind, None)}
    if policy == "copy":
        number = 1
        base = target
        while target.exists() or target.is_symlink():
            target = base.with_stem(f"{base.stem}_{number}")
            number += 1
    with tempfile.TemporaryDirectory(prefix=".export-", dir=directory) as temp:
        candidate = Path(temp) / target.name
        attempts = [(15, 75), (12, 60), (10, 45), (8, 30)] if kind == "sticker" else [(15, 0)]
        for fps, quality in attempts:
            args = [
                "ffmpeg",
                "-v",
                "error",
                "-nostdin",
                "-y",
                "-ss",
                f"{start:.6f}",
                "-t",
                f"{end - start:.6f}",
                "-i",
                str(row["file"]),
                "-an",
                "-filter_complex_threads",
                "1",
            ]
            if kind == "gif":
                graph = (
                    f"scale=iw*sar:ih,setsar=1,fps={fps},scale={width}:-1:flags=lanczos,split[a][b];"
                    "[a]palettegen[p];[b][p]paletteuse"
                )
                args += ["-filter_complex", graph, "-loop", "0"]
            else:
                graph = (
                    f"scale=iw*sar:ih,setsar=1,fps={fps},scale=512:512:force_original_aspect_ratio=decrease,"
                    "format=rgba,pad=512:512:(ow-iw)/2:(oh-ih)/2:color=0x00000000,setsar=1"
                )
                args += [
                    "-vf",
                    graph,
                    "-c:v",
                    "libwebp_anim",
                    "-quality",
                    str(quality),
                    "-loop",
                    "0",
                ]
            run_command([*args, str(candidate)], stop)
            if kind == "sticker" and candidate.stat().st_size > 512_000:
                continue
            details = validate_animation(candidate, kind, end - start)
            if stop.is_set():
                raise ExportStopped()
            atomic_publish(candidate, target)
            return {"path": str(target), **details}
    raise ValueError("Cannot fit sticker into 500 KB. Choose a shorter range.")
