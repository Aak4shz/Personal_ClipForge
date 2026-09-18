"""The ``report`` command: print or export a job report (FR-LOG-04, FR-CLI-01)."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Annotated, Any, cast

import typer
from rich.console import Console
from rich.table import Table

from clipforge.cli.options import load_cli_config
from clipforge.core.constants import ExitCode, JobState
from clipforge.core.errors import UsageError
from clipforge.reporting.report import build_job_report, read_report
from clipforge.storage.db import _connect
from clipforge.storage.repo import job_exists, load_job, load_job_clips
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


def _load_or_build_report(
    *,
    input_path: Path | None,
    output: Path | None,
    job_id: int | None,
) -> dict[str, Any]:
    if output is not None and job_id is None and input_path is None:
        disk_report = read_report(output)
        if disk_report is not None:
            return disk_report

    db_path = _open_db()
    job: dict[str, object] | None = None
    if job_id is not None:
        job = load_job(db_path, job_id)
    elif input_path is not None:
        out_dir = output or Path(f"./{input_path.stem}")
        found = job_exists(db_path, input_path, out_dir)
        if found is not None:
            job = load_job(db_path, found[0])
        else:
            disk_report = read_report(out_dir)
            if disk_report is not None:
                return disk_report

    if job is None:
        raise UsageError(
            what="no job found for report",
            meaning="pass an input path, --output folder with report.json, or --job-id",
            fix="run `clipforge status` to see recorded job ids",
        )

    out_dir = Path(cast(str, job["output_dir"]))
    disk_report = read_report(out_dir)
    if disk_report is not None and disk_report.get("job_id") == job["id"]:
        return disk_report

    resolved_id = cast(int, job["id"])
    clips = load_job_clips(db_path, resolved_id)
    elapsed = max(
        0.0,
        float(cast(float, job["updated_at"])) - float(cast(float, job["created_at"])),
    )
    return build_job_report(
        job_id=resolved_id,
        input_path=Path(cast(str, job["input_path"])),
        output_dir=out_dir,
        state=JobState(cast(str, job["state"])),
        total_clips=cast(int, job["total_clips"]),
        completed_clips=cast(int, job["completed_clips"]),
        failed_clips=cast(int, job["failed_clips"]),
        review_clips=cast(int, job["review_clips"]),
        elapsed_seconds=elapsed,
        clips=clips,
    )


def run(
    input_path: Annotated[
        Path | None,
        typer.Argument(help="Optional video file whose job report to print or export."),
    ] = None,
    output: Annotated[
        Path | None,
        typer.Option(
            "--output",
            "-o",
            help="Output directory containing the job or report.json.",
        ),
    ] = None,
    job_id: Annotated[
        int | None,
        typer.Option(
            "--job-id",
            "-j",
            help="Explicit database job ID.",
        ),
    ] = None,
    export_path: Annotated[
        Path | None,
        typer.Option(
            "--export",
            "-e",
            help="Write the JSON report to this file path.",
        ),
    ] = None,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Print the report as JSON."),
    ] = False,
) -> None:
    """Print or export a structured job report."""
    report = _load_or_build_report(input_path=input_path, output=output, job_id=job_id)

    if export_path is not None:
        export_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = export_path.with_name(f".{export_path.name}.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(report, f, indent=2, sort_keys=True)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, export_path)

    if json_output:
        typer.echo(json.dumps(report, indent=2))
        raise typer.Exit(code=ExitCode.SUCCESS.value)

    console = Console()
    summary = Table(title=f"Job Report (ID {report['job_id']})", show_lines=False)
    summary.add_column("Field", style="bold cyan")
    summary.add_column("Value")
    summary.add_row("Input", str(report["input_path"]))
    summary.add_row("Output", str(report["output_dir"]))
    summary.add_row("State", str(report["state"]))
    summary.add_row("Expected clips", str(report["expected_clips"]))
    summary.add_row("Completed clips", str(report["completed_clips"]))
    summary.add_row("Review clips", str(report["review_clips"]))
    summary.add_row("Failed clips", str(report["failed_clips"]))
    summary.add_row("Total encodes", str(report["total_encodes"]))
    summary.add_row("Degraded clips", str(report["degraded_clips"]))
    summary.add_row("Elapsed", f"{report['total_time_seconds']} s")

    largest = report.get("largest_clip")
    if isinstance(largest, dict):
        summary.add_row(
            "Largest clip",
            f"clip #{largest.get('index')} ({int(largest.get('size_bytes', 0)):,} bytes)",
        )
    console.print(summary)

    failures = report.get("failures") or []
    if failures:
        f_table = Table(title="Failures / Needs Review", show_lines=False)
        f_table.add_column("Clip", justify="right")
        f_table.add_column("State")
        f_table.add_column("Details")
        for item in failures:
            f_table.add_row(
                str(item.get("index")),
                str(item.get("state")),
                str(item.get("error") or "-"),
            )
        console.print(f_table)

    if report.get("recovery_command"):
        console.print(f"next: [cyan]{report['recovery_command']}[/cyan]")
    if export_path is not None:
        console.print(f"[green]Exported report:[/green] {export_path}")
    raise typer.Exit(code=ExitCode.SUCCESS.value)
