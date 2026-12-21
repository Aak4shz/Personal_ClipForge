"""XDG-aware location resolvers (NFR-09).

ARCHITECTURE.md 4.1 allows core/ to import from utils/, which is why these
live here instead of inside a module above core. Each resolver honors its
environment variable when it names an absolute path, and falls back to the
XDG default otherwise, per the XDG base directory specification.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import BinaryIO

from clipforge.core.errors import UsageError


def _xdg_dir(env_var: str, default: Path) -> Path:
    """Return an XDG base directory: the env var when absolute, the default otherwise."""
    value = os.environ.get(env_var, "").strip()
    if value and os.path.isabs(value):
        return Path(value)
    return default


def config_home() -> Path:
    """Return $XDG_CONFIG_HOME or ~/.config."""
    return _xdg_dir("XDG_CONFIG_HOME", Path.home() / ".config")


def data_home() -> Path:
    """Return $XDG_DATA_HOME or ~/.local/share."""
    return _xdg_dir("XDG_DATA_HOME", Path.home() / ".local/share")


def state_home() -> Path:
    """Return $XDG_STATE_HOME or ~/.local/state."""
    return _xdg_dir("XDG_STATE_HOME", Path.home() / ".local/state")


def ensure_private_dir(path: Path) -> Path:
    """Create missing directories with private permissions."""
    for directory in reversed((path, *path.parents)):
        try:
            directory.mkdir(mode=0o700)
        except FileExistsError:
            if stat.S_ISDIR(directory.lstat().st_mode):
                continue
            raise UsageError(what=f"not a real directory: {directory}") from None
        except OSError as exc:
            raise UsageError(
                what=f"cannot create directory: {directory}", meaning=str(exc)
            ) from exc
    return path


def open_private_file(path: str | Path, flags: int) -> int:
    """Open a regular file with one link, creating it with private permissions."""
    try:
        fd = os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        try:
            info = os.fstat(fd)
            if stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                if info.st_uid != os.geteuid():
                    raise UsageError(what=f"file is owned by another user: {path}")
                if info.st_mode & 0o077:
                    os.fchmod(fd, 0o600)
                return fd
            raise UsageError(what=f"expected a regular file with one link: {path}")
        except BaseException:
            os.close(fd)
            raise
    except OSError as exc:
        raise UsageError(what=f"cannot open file: {path}", meaning=str(exc)) from exc


def open_regular_file(path: Path) -> BinaryIO:
    """Open a local regular file without following its final link or blocking on a FIFO."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(f"expected a regular file: {path}")
        return os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise


def ensure_contained_path(base_dir: Path, target: Path) -> Path:
    """Verify target stays inside base_dir after resolution (FR-SEC-03)."""
    resolved_base = base_dir.resolve()
    resolved_target = target.resolve()
    if not resolved_target.is_relative_to(resolved_base):
        raise UsageError(
            what=f"path escapes output folder: {target}",
            meaning=f"resolved path {resolved_target} is outside {resolved_base}",
            fix="use a relative path that stays inside the chosen output folder",
        )
    return resolved_target


def validate_output_dir(input_path: Path, output_dir: Path) -> None:
    """Refuse jobs where input and output paths overlap (FR-SEC-03)."""
    in_res = input_path.resolve()
    out_res = output_dir.resolve()
    if out_res == in_res:
        raise UsageError(
            what=f"input and output paths overlap: {output_dir}",
            meaning="the output folder cannot be the same path as the input",
            fix="choose a separate --output directory for the generated clips",
        )
    if in_res.is_dir() and out_res.is_relative_to(in_res):
        raise UsageError(
            what=f"output folder is inside input folder: {output_dir}",
            meaning="writing clips inside the scanned input directory would mix inputs and outputs",
            fix="choose an --output directory outside the input directory",
        )
    if in_res.is_relative_to(out_res / ".clipforge_tmp") or (
        in_res.parent == out_res
        and in_res.name in {"manifest.json", "report.json", "exports.json", ".clipforge.lock"}
    ):
        raise UsageError(
            what=f"input overlaps an internal job path: {in_res}",
            fix="choose a different output directory",
        )
    if in_res.is_file() and in_res.parent == out_res and in_res.suffix.lower() == ".webm":
        raise UsageError(
            what=f"output folder overlaps WebM input directory: {output_dir}",
            meaning="writing WebM clips into the same folder as a WebM input risks overwriting it",
            fix="choose a dedicated --output subdirectory",
        )
