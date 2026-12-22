"""The ``batch`` command: split many videos in one run (Phase 12, FR-INP-01/02).

Each video gets its own output folder and its own job row. One bad input is
reported and skipped; it never touches another video's output. The aggregate
exit code stays honest: any rejection or failed job means COMPLETED_WITH_ISSUES
(RULE-74).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table

from clipforge.cli.exit_codes import ExitCode
from clipforge.cli.inputs import expand_inputs
from clipforge.cli.options import load_cli_config
from clipforge.core.constants import JobState
from clipforge.core.errors import ClipForgeError, UsageError
from clipforge.manager.scheduler import ClipResult, JobResult, run_job
from clipforge.monitoring.dashboard import Dashboard
from clipforge.planner.plan import plan_job
from clipforge.probe.ffprobe import run_ffprobe
from clipforge.probe.metadata import normalize
from clipforge.storage.db import _connect
from clipforge.storage.repo import job_exists, jobs_at_output
from clipforge.storage.schema import init_schema
from clipforge.utils.paths import (
    open_regular_file,
    validate_output_dir,
)

_VALID_PROFILES = ("fast", "balanced", "best")


def _validate_options(duration: float, profile: str) -> None:
    if not 1.0 <= duration <= 600.0:
        raise UsageError(
            what=f"invalid clip duration: {duration}",
            meaning="clip duration must be between 1 and 600 seconds",
            fix="use --duration with a value from 1 to 600",
        )
    if profile not in _VALID_PROFILES:
        raise UsageError(
            what=f"invalid profile: '{profile}'",
            meaning="profile must be 'fast', 'balanced', or 'best'",
            fix="use --profile fast, --profile balanced, or --profile best",
        )


def _unique_out_dir(db_path: Path, root: Path, source: Path, used: set[Path]) -> Path:
    stem = source.stem
    candidate = root / stem
    suffix = 2
    while candidate in used or (
        not job_exists(db_path, source, candidate)
        and (candidate.exists() or candidate.is_symlink() or jobs_at_output(db_path, candidate))
    ):
        candidate = root / f"{stem}_{suffix}"
        suffix += 1
    used.add(candidate)
    return candidate


def _validate_readable(path: Path) -> str | None:
    if not path.is_file():
        return f"{path}: not a regular file"
    try:
        open_regular_file(path.resolve(strict=True)).close()
    except OSError as exc:
        return f"{path}: cannot read ({exc})"
    return None


def run(
    inputs: Annotated[
        list[Path],
        typer.Argument(help="Video files and/or folders to process."),
    ],
    output: Annotated[
        Path | None,
        typer.Option(
            "--output",
            "-o",
            help=(
                "Root output folder; each video gets <root>/<video_name>/ "
                "(default: ./<video_name>/)."
            ),
        ),
    ] = None,
    recursive: Annotated[
        bool,
        typer.Option("--recursive", "-r", help="Descend into subfolders when scanning folders."),
    ] = False,
    yes: Annotated[
        bool,
        typer.Option("--yes", "-y", help="Proceed without the interactive confirmation."),
    ] = False,
    duration: Annotated[
        float | None,
        typer.Option("--duration", "-d", help="Target clip duration in seconds (1 to 600)."),
    ] = None,
    profile: Annotated[
        str | None,
        typer.Option("--profile", "-p", help="Encoding profile: fast, balanced, or best."),
    ] = None,
    no_dashboard: Annotated[
        bool,
        typer.Option("--no-dashboard", help="Use plain log lines instead of the live dashboard."),
    ] = False,
    json_progress: Annotated[
        bool,
        typer.Option("--json-progress", help="Emit machine-readable progress as JSON lines."),
    ] = False,
) -> None:
    """Split many videos, each into its own output folder."""
    console = Console()
    overrides: dict[str, object] = {}
    if duration is not None:
        overrides["processing.clip_duration_seconds"] = duration
    if profile is not None:
        overrides["output.profile"] = profile
    cfg = load_cli_config(overrides=overrides)
    duration = cfg.processing.clip_duration_seconds
    _validate_options(duration, cfg.output.profile)

    accepted, rejected = expand_inputs(inputs, recursive=recursive)
    readable: list[Path] = []
    for path in accepted:
        problem = _validate_readable(path)
        if problem is None:
            readable.append(path)
        else:
            rejected.append(problem)

    root = output if output is not None else Path(".")

    if readable and not yes:
        if not sys.stdin.isatty():
            raise UsageError(
                what="batch confirmation required",
                meaning="stdin is not a terminal, so the batch cannot ask for confirmation",
                fix="pass --yes to run non-interactively",
            )
        console.print(f"[bold cyan]Batch:[/bold cyan] {len(readable)} video(s)")
        for path in readable:
            console.print(f"  {path}")
        typer.confirm("Proceed?", abort=True)

    db_path = cfg.paths.database
    if readable:
        conn = _connect(db_path)
        try:
            init_schema(conn)
        finally:
            conn.close()

    used_dirs: set[Path] = set()
    results: list[tuple[Path, Path, JobResult]] = []

    interrupted = False
    for index, input_path in enumerate(readable, start=1):
        out_dir = _unique_out_dir(db_path, root, input_path, used_dirs)
        if json_progress:
            typer.echo(
                json.dumps(
                    {
                        "event": "batch_input",
                        "index": index,
                        "total_inputs": len(readable),
                        "input": str(input_path),
                        "output": str(out_dir),
                    }
                )
            )
        else:
            console.print(
                f"\n[bold cyan]({index}/{len(readable)})[/bold cyan] {input_path.name} "
                f"-> [green]{out_dir}[/green]"
            )

        existing = job_exists(db_path, input_path, out_dir)
        if existing is not None:
            rejected.append(
                f"{input_path}: a job already exists in {out_dir} (state {existing[1]}); "
                "open Jobs and choose Resume, or select another output folder"
            )
            if not json_progress:
                console.print("[yellow]skip[/yellow] existing job for this input/output")
            continue

        dashboard: Dashboard | None = None
        try:
            probe_data = normalize(run_ffprobe(input_path), input_path)
            if not probe_data.has_video:
                raise UsageError(
                    what=f"input has no video stream: {input_path}",
                    meaning="ClipForge splits video; audio-only files are not supported",
                    fix="provide a file with a video track",
                )
            if probe_data.duration_seconds is None or probe_data.duration_seconds <= 0:
                raise UsageError(
                    what=f"cannot determine duration: {input_path}",
                    meaning="the container or streams do not expose a duration",
                    fix="remux with ffmpeg first, or check that the file is not truncated",
                )

            validate_output_dir(input_path, out_dir)
            plan = plan_job(
                probe=probe_data,
                clip_duration_seconds=duration,
                tail_policy=cfg.processing.tail_policy,
                min_tail_seconds=cfg.processing.min_tail_seconds,
                audio_channels_policy=cfg.output.audio_channels,
                target_bytes=cfg.output.target_size_bytes,
            )

            dashboard = Dashboard(
                console,
                total_clips=plan.clip_count,
                enabled=True,
                json_progress=json_progress,
                no_dashboard=no_dashboard,
                clip_duration_seconds=duration,
                max_size_bytes=cfg.output.max_size,
                output_dir=out_dir,
            )
            dashboard.start()

            def _on_done(
                result: ClipResult,
                dash: Dashboard = dashboard,
            ) -> None:
                dash.on_clip_done(
                    result.index,
                    result.state.value,
                    result.size_bytes,
                    result.error_message,
                )

            job_result = run_job(
                plan=plan,
                probe=probe_data,
                config=cfg,
                output_dir=out_dir,
                db_path=db_path,
                on_clip_start=dashboard.on_clip_start,
                on_clip_progress=dashboard.on_clip_progress,
                on_clip_done=_on_done,
                on_clip_phase=dashboard.on_clip_phase,
                on_job_started=dashboard.on_job_started,
            )
            results.append((input_path, out_dir, job_result))
            if job_result.state == JobState.INTERRUPTED:
                interrupted = True
                break
        except ClipForgeError as exc:
            rejected.append(f"{input_path}: {exc.what}")
            if not json_progress:
                console.print(f"[red]rejected[/red] {exc.what}")
        except Exception as exc:
            rejected.append(f"{input_path}: {exc}")
            if not json_progress:
                console.print(f"[red]failed[/red] {input_path}: {exc}")
        finally:
            if dashboard is not None:
                dashboard.close()

    completed_jobs = sum(1 for _, _, result in results if result.state == JobState.COMPLETED)
    issues = len(rejected) + len(results) - completed_jobs

    if json_progress:
        typer.echo(
            json.dumps(
                {
                    "event": "batch_end",
                    "interrupted": interrupted,
                    "jobs": len(results),
                    "completed_jobs": completed_jobs,
                    "issues": issues,
                    "rejected": rejected,
                },
                sort_keys=True,
            )
        )
    else:
        _render_summary(console, results, rejected, root)
        console.print(f"{completed_jobs} completed, {issues} issue(s).")

    if interrupted:
        raise typer.Exit(code=ExitCode.INTERRUPTED.value)
    if issues == 0:
        raise typer.Exit(code=ExitCode.SUCCESS.value)
    if completed_jobs == 0:
        raise typer.Exit(code=ExitCode.FATAL.value)
    raise typer.Exit(code=ExitCode.COMPLETED_WITH_ISSUES.value)


def _render_summary(
    console: Console,
    results: list[tuple[Path, Path, JobResult]],
    rejected: list[str],
    root: Path,
) -> None:
    table = Table(title="Batch summary")
    table.add_column("Input")
    table.add_column("Output")
    table.add_column("State")
    table.add_column("Clips", justify="right")
    for input_path, out_dir, result in results:
        table.add_row(
            input_path.name,
            str(out_dir),
            result.state.value,
            f"{result.completed_clips}/{result.total_clips}",
        )
    console.print(table)
    if rejected:
        console.print("[bold yellow]Rejected / skipped:[/bold yellow]")
        for reason in rejected:
            console.print(f"  [yellow]-[/yellow] {reason}")
    console.print(f"Root: [green]{root}[/green]")
