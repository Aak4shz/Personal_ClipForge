"""The ``clean`` command: remove orphan .part and temporary files safely (FR-CLI-01)."""

from __future__ import annotations

import contextlib
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console

from clipforge.core.constants import ExitCode
from clipforge.core.errors import UsageError
from clipforge.manager.locks import JobLock


def _find_orphans(output_dir: Path) -> list[Path]:
    """Locate orphan temporary artifacts; never touch finished clips, manifest, or report."""
    candidates: list[Path] = []
    tmp_dir = output_dir / ".clipforge_tmp"
    if not tmp_dir.is_symlink() and tmp_dir.is_dir():
        for p in sorted(tmp_dir.iterdir()):
            if (
                not p.is_symlink()
                and p.is_file()
                and (p.name.endswith(".part") or "_passlog" in p.name)
            ):
                candidates.append(p)
    for pattern in (
        "*.part",
        "*_passlog*",
        ".manifest.json.tmp",
        ".report.json.tmp",
        ".manifest.json.tmp-*",
        ".report.json.tmp-*",
    ):
        for p in sorted(output_dir.glob(pattern)):
            if not p.is_symlink() and p.is_file() and p not in candidates:
                candidates.append(p)
    return candidates


def run(
    output_dir: Annotated[
        Path | None,
        typer.Argument(help="Output directory to clean (default: current directory)."),
    ] = None,
    input_path: Annotated[
        Path | None,
        typer.Option(
            "--input",
            "-i",
            help="Infer output directory ./<video_name>/ from the input file name.",
        ),
    ] = None,
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", "-n", help="List orphan temp files without deleting them."),
    ] = False,
) -> None:
    """Remove orphan .part, passlog, and temp files while holding the output lock."""
    target = output_dir or (Path(f"./{input_path.stem}") if input_path is not None else Path("."))
    if not target.exists():
        raise UsageError(
            what=f"output directory not found: {target}",
            meaning="there is no folder at that path to clean",
            fix="pass an existing split output directory",
        )
    if not target.is_dir():
        raise UsageError(
            what=f"not a directory: {target}",
            meaning="clipforge clean expects an output directory",
            fix="pass the directory path containing .clipforge_tmp or .part files",
        )

    console = Console()
    with JobLock(target):
        orphans = _find_orphans(target)
        if not orphans:
            console.print(f"[green]Clean:[/green] no orphan temp files in {target}")
            raise typer.Exit(code=ExitCode.SUCCESS.value)

        total_bytes = sum(p.stat().st_size for p in orphans if p.exists())
        if dry_run:
            console.print(
                f"[yellow]Dry run:[/yellow] would remove {len(orphans)} file(s) "
                f"({total_bytes:,} bytes) in {target}:"
            )
            for p in orphans:
                console.print(f"  {p}")
            raise typer.Exit(code=ExitCode.SUCCESS.value)

        removed = 0
        for p in orphans:
            with contextlib.suppress(OSError):
                p.unlink(missing_ok=True)
                removed += 1

        tmp_dir = target / ".clipforge_tmp"
        if not tmp_dir.is_symlink() and tmp_dir.is_dir():
            with contextlib.suppress(OSError):
                if not any(tmp_dir.iterdir()):
                    tmp_dir.rmdir()

        console.print(
            f"[bold green]Cleaned:[/bold green] removed {removed} orphan file(s) "
            f"({total_bytes:,} bytes) in {target}"
        )
        raise typer.Exit(code=ExitCode.SUCCESS.value)
