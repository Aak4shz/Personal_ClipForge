"""Atomic manifest.json writer: write temp, fsync, os.replace, after every clip.

The manifest is a portable mirror of the database for each output folder,
updated after every clip finishes (RULE-08 style atomicity).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import cast

from clipforge.utils.atomic import atomic_write_json


def write_manifest(
    output_dir: Path,
    job_id: int,
    clips: list[dict[str, object]],
    *,
    input_path: str | None = None,
    config_snapshot: dict[str, object] | None = None,
    state: str | None = None,
    total_clips: int | None = None,
    completed_clips: int | None = None,
    failed_clips: int | None = None,
    review_clips: int | None = None,
) -> None:
    """Atomically write manifest.json into output_dir.

    Writes to a temp file in the same directory, fsyncs file data, then
    os.replace() over manifest.json, then fsyncs the parent directory.
    Never leaves a partial manifest on disk.
    """
    output_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = output_dir / "manifest.json"

    payload: dict[str, object] = {
        "job_id": job_id,
        "clip_count": len(clips),
        "clips": clips,
    }
    if input_path is not None:
        payload["input_path"] = input_path
    if config_snapshot is not None:
        payload["config_snapshot"] = config_snapshot
    if state is not None:
        payload["state"] = state
    if total_clips is not None:
        payload["total_clips"] = total_clips
    if completed_clips is not None:
        payload["completed_clips"] = completed_clips
    if failed_clips is not None:
        payload["failed_clips"] = failed_clips
    if review_clips is not None:
        payload["review_clips"] = review_clips

    atomic_write_json(manifest_path, payload)


def manifest_clips(manifest: dict[str, object] | None) -> dict[int, dict[str, object]]:
    """Index the portable manifest and reject ambiguous clip identities."""
    rows = manifest.get("clips") if manifest is not None else None
    if not isinstance(rows, list):
        raise ValueError("manifest is missing or has no clip list")
    clips: dict[int, dict[str, object]] = {}
    for row in rows:
        index = row.get("index") if isinstance(row, dict) else None
        if type(index) is not int or index < 1 or index in clips:
            raise ValueError("manifest contains an invalid or duplicate clip index")
        clips[index] = row
    return clips


def read_manifest(output_dir: Path) -> dict[str, object] | None:
    """Read manifest.json from output_dir, or None if missing/invalid."""
    manifest_path = output_dir / "manifest.json"
    if manifest_path.is_symlink() or not manifest_path.is_file():
        return None
    try:
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
        return cast(dict[str, object], payload) if isinstance(payload, dict) else None
    except (OSError, ValueError):
        return None
