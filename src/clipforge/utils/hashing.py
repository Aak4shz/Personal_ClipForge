"""Streaming SHA-256 and verification of legacy sampled source fingerprints."""

from __future__ import annotations

import hashlib
import os
from collections.abc import Mapping
from pathlib import Path

from clipforge.core.errors import UsageError
from clipforge.utils.paths import open_regular_file

_CHUNK = 1 * 1024 * 1024  # 1 MiB


def source_version(path: Path) -> tuple[int, int, int, int, int]:
    """Detect ordinary changes and replacements while a verified source is in use."""
    info = path.stat(follow_symlinks=False)
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def sha256_file(path: Path) -> str:
    """Compute the full-file SHA-256 hex digest in bounded 1 MiB chunks."""
    h = hashlib.sha256()
    with open_regular_file(path) as f:
        for chunk in iter(lambda: f.read(_CHUNK), b""):
            h.update(chunk)
    return h.hexdigest()


def fingerprints_match(stored: object, current: Mapping[str, int | str]) -> bool:
    """Compare a stored config_snapshot fingerprint (dict or sha256 str) against current."""
    if stored is None:
        return True
    if isinstance(stored, str):
        return stored == current.get("sha256")
    if isinstance(stored, Mapping):
        if "size_bytes" in stored and stored.get("size_bytes") != current.get("size_bytes"):
            return False
        return stored.get("sha256") == current.get("sha256")
    return False


def fingerprint(path: Path, *, legacy: bool = False) -> dict[str, int | str]:
    """Hash the entire source in bounded chunks, or verify an old sampled record."""
    h = hashlib.sha256()
    with open_regular_file(path.resolve(strict=True)) as f:
        before = os.fstat(f.fileno())
        size = before.st_size
        if not legacy or size <= 3 * _CHUNK:
            for chunk in iter(lambda: f.read(_CHUNK), b""):
                h.update(chunk)
        else:
            # First 1 MiB
            h.update(f.read(_CHUNK))
            # Middle 1 MiB
            mid = size // 2 - _CHUNK // 2
            f.seek(mid)
            h.update(f.read(_CHUNK))
            # Last 1 MiB
            f.seek(size - _CHUNK)
            h.update(f.read(_CHUNK))
        after = os.fstat(f.fileno())
        if (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
            after.st_size,
            after.st_mtime_ns,
            after.st_ctime_ns,
        ):
            raise UsageError(what=f"source changed while checking its identity: {path}")
    result: dict[str, int | str] = {"size_bytes": size, "sha256": h.hexdigest()}
    if not legacy:
        result["algorithm"] = "sha256"
    return result


def source_matches(path: Path, stored: object) -> bool:
    """Select the recorded algorithm for older jobs and fully hashed new jobs."""
    if stored is None:
        return True
    algorithm = stored.get("algorithm") if isinstance(stored, Mapping) else None
    if algorithm is not None and algorithm != "sha256":
        return False
    try:
        return fingerprints_match(stored, fingerprint(path, legacy=algorithm is None))
    except OSError as exc:
        raise UsageError(what=f"cannot check source identity: {path}", meaning=str(exc)) from exc
