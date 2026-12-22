"""The ``cancel`` command: cancel a paused or interrupted job (Phase 11).

Marks a PAUSED or INTERRUPTED job CANCELLED. Completed clips remain on disk
(RULE-66); nothing is deleted.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console

from clipforge.cli.options import load_cli_config
from clipforge.core.constants import ExitCode, JobState
from clipforge.core.errors import UsageError
from clipforge.manager.locks import JobLock
from clipforge.storage.db import _connect
from clipforge.storage.repo import job_exists, set_job_state
from clipforge.storage.schema import init_schema
from clipforge.utils.paths import open_regular_file


def _validate_input(input_path: Path) -> None:
    """Validate that the input exists, is a regular file, and is readable."""
    if not input_path.exists():
        raise UsageError(
            what=f"input file not found: {input_path}",
            meaning="the file does not exist at the given path",
            fix="check the path spelling; use an absolute path if unsure",
        )
    if not input_path.is_file():
        raise UsageError(
            what=f"input is not a regular file: {input_path}",
            meaning="the path points to a directory or special file",
            fix="provide a path to a regular media file",
        )
    try:
        open_regular_file(input_path.resolve(strict=True)).close()
    except OSError as exc:
        raise UsageError(
            what=f"cannot read input file: {input_path}",
            meaning=str(exc),
            fix="check file permissions; run as a user with read access",
        ) from exc


def run(
    input_path: Annotated[
        Path,
        typer.Argument(help="Path to the video file whose job to cancel."),
    ],
    output: Annotated[
        Path | None,
        typer.Option(
            "--output",
            "-o",
            help="Output directory of the job to cancel (default: ./<video_name>/).",
        ),
    ] = None,
) -> None:
    """Cancel a paused or interrupted job; completed clips stay on disk."""
    console = Console()
    _validate_input(input_path)

    out_dir = output or Path(f"./{input_path.stem}")

    cfg = load_cli_config()
    db_path = cfg.paths.database
    conn = _connect(db_path)
    try:
        init_schema(conn)
    finally:
        conn.close()

    with JobLock(out_dir):
        found = job_exists(db_path, input_path, out_dir)
        if found is None:
            raise UsageError(
                what=f"no job to cancel for {input_path} -> {out_dir}",
                meaning="no clipforge job row exists for this input and output folder",
                fix="run `psclip split <input> --output <out_dir>` first to create a job",
            )
        job_id, _state = found

        if _state not in {JobState.PAUSED.value, JobState.INTERRUPTED.value}:
            raise UsageError(
                what=f"cannot cancel job {job_id} in state {_state}",
                meaning="only paused or interrupted jobs can be cancelled",
                fix="wait for the job to finish, or use a different command",
            )

        if not set_job_state(db_path, job_id, JobState.CANCELLED, expected=_state):
            raise UsageError(what=f"job {job_id} changed state before cancellation")
        console.print(
            f"[bold yellow]Cancelled:[/bold yellow] job {job_id} in [green]{out_dir}[/green] "
            f"(was {_state}); completed clips remain on disk"
        )
        raise typer.Exit(code=ExitCode.SUCCESS.value)
