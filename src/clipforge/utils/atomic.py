"""Atomic file publishing via fsync and os.replace (RULE-08, FR-RES-05)."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from clipforge.utils.paths import open_regular_file


def atomic_publish(src_path: Path, dst_path: Path, *, replace: bool = True) -> None:
    """Publish a completed file atomically by flushing, fsyncing, and replacing.

    Args:
        src_path: Path to the source file (e.g. .part file).
        dst_path: Path to the target published file.
        replace: Allow replacing an existing destination.

    Raises:
        FileNotFoundError: If src_path does not exist.
        OSError: If an operating system error occurs during fsync or replace.
    """
    if not src_path.exists():
        raise FileNotFoundError(f"source file for atomic publish does not exist: {src_path}")

    dst_path.parent.mkdir(parents=True, exist_ok=True)

    # 1. Flush and fsync file data to disk
    with open_regular_file(src_path) as f:
        os.fsync(f.fileno())

    # 2. Publish atomically on the same filesystem.
    if replace:
        os.replace(src_path, dst_path)
    else:
        os.link(src_path, dst_path, follow_symlinks=False)
        src_path.unlink()

    # 3. Fsync target parent directory for directory entry durability
    if hasattr(os, "O_DIRECTORY"):
        try:
            dir_fd = os.open(dst_path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        except OSError:
            pass


def atomic_write_json(path: Path, payload: dict[str, object], *, replace: bool = True) -> None:
    """Write JSON through a uniquely created file next to its destination."""
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}.tmp-", delete=False
    ) as f:
        temp = Path(f.name)
        try:
            json.dump(payload, f, indent=2, sort_keys=True, allow_nan=False)
            f.close()
            atomic_publish(temp, path, replace=replace)
        finally:
            temp.unlink(missing_ok=True)
