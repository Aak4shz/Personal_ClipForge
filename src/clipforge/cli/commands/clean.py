"""Preview or remove orphan encoding files from a ClipForge job."""

from __future__ import annotations

import os
import re
import stat
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console

from clipforge.core.errors import UsageError
from clipforge.manager.locks import JobLock
from clipforge.storage.manifest import manifest_clips, read_manifest

_ENCODING_TEMP = re.compile(r"clip_([0-9]{4,20})\.webm(?:\.part|_passlog-0\.log(?:\.mbtree)?)")


def _job_clip_count(target: Path) -> int:
    manifest = read_manifest(target)
    if manifest is not None:
        job_id = manifest.get("job_id")
        try:
            clips = manifest_clips(manifest)
            total = manifest.get("total_clips", max(clips, default=0))
            if type(job_id) is int and job_id > 0 and type(total) is int and total >= 0:
                return total
        except ValueError:
            pass
    raise UsageError(
        what=f"no valid ClipForge manifest in {target}",
        fix="pass a ClipForge job output directory",
    )


def run(
    output_dir: Annotated[
        Path | None, typer.Argument(help="ClipForge job output directory.")
    ] = None,
    input_path: Annotated[
        Path | None,
        typer.Option("--input", "-i", help="Select ./<video_name>/ from an input filename."),
    ] = None,
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", "-n", help="Preview cleanup (the default)."),
    ] = False,
    yes: Annotated[bool, typer.Option("--yes", help="Delete the listed orphan files.")] = False,
) -> None:
    """Preview orphan encoding files. Pass --yes to delete them."""
    if output_dir is not None:
        target = output_dir
    elif input_path is not None:
        target = Path(input_path.stem)
    else:
        raise UsageError(
            what="cleanup requires an output directory",
            fix="pass a ClipForge output directory or select it with --input",
        )
    if target.is_symlink() or not target.is_dir():
        raise UsageError(what=f"not a regular job directory: {target}")

    _job_clip_count(target)
    console = Console()
    with JobLock(target):
        total = _job_clip_count(target)
        scratch = target / ".clipforge_tmp"
        try:
            fd = os.open(scratch, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except FileNotFoundError:
            console.print(f"No orphan encoding files in {target}", markup=False)
            return
        except OSError as exc:
            raise UsageError(
                what=f"cannot open cleanup directory {scratch}", meaning=str(exc)
            ) from exc

        try:
            width = max(4, len(str(total)))
            files: list[str] = []
            for name in sorted(os.listdir(fd)):
                match = _ENCODING_TEMP.fullmatch(name)
                if match is None or len(match[1]) != width or not 1 <= int(match[1]) <= total:
                    continue
                file_stat = os.stat(name, dir_fd=fd, follow_symlinks=False)
                if stat.S_ISREG(file_stat.st_mode):
                    files.append(name)

            if not files:
                console.print(f"No orphan encoding files in {target}", markup=False)
                return
            console.print(f"Orphan encoding files in {target}", markup=False)
            for name in files:
                console.print(f"  {scratch / name}", markup=False)
            if dry_run or not yes:
                console.print("Dry run. Pass --yes to delete these files.")
                return
            for name in files:
                os.unlink(name, dir_fd=fd)
            console.print(f"Removed {len(files)} orphan encoding file(s).")
        except OSError as exc:
            raise UsageError(
                what=f"cleanup could not finish in {scratch}", meaning=str(exc)
            ) from exc
        finally:
            os.close(fd)
