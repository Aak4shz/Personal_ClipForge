"""Fingerprint hashing: size plus SHA-256 of first/middle/last 1 MiB.

Used to detect whether an on-disk file is the same logical clip that the
database recorded, without re-reading the whole file.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from pathlib import Path

_CHUNK = 1 * 1024 * 1024  # 1 MiB


def sha256_file(path: Path) -> str:
    """Compute the full-file SHA-256 hex digest in bounded 1 MiB chunks."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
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


def fingerprint(path: Path) -> dict[str, int | str]:
    """Return a fingerprint dict for the file at path.

    Keys: size_bytes, sha256 (hex of first/middle/last 1 MiB chunks).
    Files smaller than 3 MiB hash their whole contents.
    """
    size = path.stat().st_size
    h = hashlib.sha256()

    with open(path, "rb") as f:
        if size <= 3 * _CHUNK:
            # Small file: hash the whole thing
            while True:
                chunk = f.read(65536)
                if not chunk:
                    break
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

    return {"size_bytes": size, "sha256": h.hexdigest()}
