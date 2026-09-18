"""The ``status`` command: inspect job and per-clip states (FR-CLI-01)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, cast

import typer
from rich.console import Console
from rich.table import Table

from clipforge.cli.options import load_cli_config
from clipforge.core.constants import ExitCode
from clipforge.core.errors import UsageError
from clipforge.storage.db import _connect
from clipforge.storage.repo import job_exists, list_jobs, load_job, load_job_clips
from clipforge.storage.schema import init_schema


def _open_db() -> Path:
    cfg = load_cli_config()
    db_path = cfg.paths.database
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = _connect(db_path)
    try:
        init_schema(conn)
    finally:
        conn.close()
    return db_path


def run(
    input_path: Annotated[
        Path | None,
        typer.Argument(help="Optional video file whose job status to show."),
    ] = None,
    output: Annotated[
        Path | None,
        typer.Option(
            "--output",
            "-o",
            help="Output directory of the job (default: ./<video_name>/).",
        ),
    ] = None,
    job_id: Annotated[
        int | None,
        typer.Option(
            "--job-id",
            "-j",
            help="Explicit database job ID to inspect.",
        ),
    ] = None,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Output job and clip status as JSON."),
    ] = False,
) -> None:
    """Show job and per-clip states from the ClipForge database."""
    db_path = _open_db()
    console = Console()

    job: dict[str, object] | None = None
    if job_id is not None:
        job = load_job(db_path, job_id)
        if job is None:
            raise UsageError(
                what=f"job {job_id} not found",
                meaning="no job row exists with that id",
                fix="run `clipforge queue list` to see available job ids",
            )
    elif input_path is not None:
        out_dir = output or Path(f"./{input_path.stem}")
        found = job_exists(db_path, input_path, out_dir)
        if found is None:
            raise UsageError(
                what=f"no job found for {input_path} -> {out_dir}",
                meaning="no clipforge job row exists for this input and output folder",
                fix=(
                    "pass --output matching the split directory, "
                    "or run `clipforge status` with no arguments"
                ),
            )
        job = load_job(db_path, found[0])
    else:
        jobs = list_jobs(db_path)
        if not jobs:
            if json_output:
                typer.echo(json.dumps({"jobs": []}, indent=2))
            else:
                console.print("[yellow]No jobs recorded yet.[/yellow]")
            raise typer.Exit(code=ExitCode.SUCCESS.value)
        if json_output:
            typer.echo(json.dumps({"jobs": jobs}, indent=2))
            raise typer.Exit(code=ExitCode.SUCCESS.value)
        table = Table(title="Recorded Jobs", show_lines=False)
        table.add_column("ID", justify="right")
        table.add_column("State")
        table.add_column("Clips", justify="right")
        table.add_column("Failed", justify="right")
        table.add_column("Review", justify="right")
        table.add_column("Input")
        table.add_column("Output")
        for j in jobs:
            table.add_row(
                str(j["id"]),
                str(j["state"]),
                f"{j['completed_clips']}/{j['total_clips']}",
                str(j["failed_clips"]),
                str(j["review_clips"]),
                Path(cast(str, j["input_path"])).name,
                str(j["output_dir"]),
            )
        console.print(table)
        raise typer.Exit(code=ExitCode.SUCCESS.value)

    assert job is not None
    resolved_id = cast(int, job["id"])
    clips = load_job_clips(db_path, resolved_id)

    if json_output:
        for clip in clips:
            if clip["quality_score"] == float("inf"):
                clip["quality_score"] = "inf"
        typer.echo(json.dumps({"job": job, "clips": clips}, indent=2, allow_nan=False))
        raise typer.Exit(code=ExitCode.SUCCESS.value)

    console.print(
        f"[bold cyan]Job {resolved_id}[/bold cyan] — state=[bold]{job['state']}[/bold] "
        f"({job['completed_clips']}/{job['total_clips']} completed, "
        f"{job['review_clips']} review, {job['failed_clips']} failed)"
    )
    console.print(f"Input:  {job['input_path']}")
    console.print(f"Output: {job['output_dir']}\n")

    if not clips:
        console.print("[yellow]No clips recorded for this job yet.[/yellow]")
        raise typer.Exit(code=ExitCode.SUCCESS.value)

    table = Table(title=f"Clips for Job {resolved_id}", show_lines=False)
    table.add_column("#", justify="right")
    table.add_column("State")
    table.add_column("Size", justify="right")
    table.add_column("CRF", justify="right")
    table.add_column("Encodes", justify="right")
    table.add_column("Degradation")
    table.add_column("Quality")
    table.add_column("Error")

    for c in clips:
        size_b = cast(int, c["size_bytes"] or 0)
        size_str = f"{size_b / 1024:.1f} KiB" if size_b > 0 else "-"
        deg = cast(list[str], c["degradation"]) if c["degradation"] else []
        q_str = (
            f"{c['quality_metric']}={cast(float, c['quality_score']):.3f}"
            if c["quality_metric"] and c["quality_score"] is not None
            else "-"
        )
        table.add_row(
            str(c["index"]),
            str(c["state"]),
            size_str,
            str(c["crf"]),
            str(c["total_encodes"]),
            ", ".join(deg) if deg else "-",
            q_str,
            str(c["error_message"] or "-"),
        )
    console.print(table)
    raise typer.Exit(code=ExitCode.SUCCESS.value)
