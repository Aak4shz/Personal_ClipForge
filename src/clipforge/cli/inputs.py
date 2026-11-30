"""Batch input expansion: files, folders, and recursive scans (Phase 12, FR-INP-01/02).

Explicit paths are accepted as given (the probe decides whether they are media).
Folder scans keep only known video extensions and ignore everything else, so a
folder full of notes does not become a folder full of errors.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

VIDEO_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".mp4",
        ".mkv",
        ".mov",
        ".avi",
        ".webm",
        ".m4v",
        ".ts",
        ".mpg",
        ".mpeg",
        ".flv",
        ".wmv",
        ".3gp",
    }
)


def expand_inputs(
    paths: Sequence[Path],
    recursive: bool = False,
) -> tuple[list[Path], list[str]]:
    """Expand files and folders into a deduplicated video list.

    Returns ``(accepted, rejections)``. Rejections are human-readable reasons;
    one bad path never stops the rest of the batch.
    """
    accepted: list[Path] = []
    rejected: list[str] = []
    seen: set[Path] = set()

    for path in paths:
        if not path.exists():
            rejected.append(f"{path}: not found")
            continue
        if path.is_file():
            _add(path, accepted, seen)
            continue
        if path.is_dir():
            found = _scan_dir(path, recursive)
            if not found:
                rejected.append(f"{path}: no video files found")
            for candidate in found:
                _add(candidate, accepted, seen)
            continue
        rejected.append(f"{path}: not a regular file or folder")

    return accepted, rejected


def _scan_dir(folder: Path, recursive: bool) -> list[Path]:
    entries = folder.rglob("*") if recursive else folder.iterdir()
    videos = [
        entry
        for entry in entries
        if entry.is_file() and entry.suffix.lower() in VIDEO_EXTENSIONS
    ]
    return sorted(videos)


def _add(path: Path, accepted: list[Path], seen: set[Path]) -> None:
    resolved = path.resolve()
    if resolved in seen:
        return
    seen.add(resolved)
    accepted.append(path)
