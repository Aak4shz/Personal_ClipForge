"""The ``queue`` command: list, pause, resume, and prioritize jobs (Phase 12).

The queue is SQLite-backed; there is no daemon. Pausing flips the job row to
PAUSED and the scheduler stops between clips. Resuming runs the existing
resume path synchronously, exactly like ``clipforge resume``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, cast

import typer
from rich.console import Console
from rich.table import Table

from clipforge.cli.exit_codes import ExitCode
from clipforge.cli.options import load_cli_config
from clipforge.core.constants import JobState
from clipforge.core.errors import UsageError
from clipforge.manager.locks import JobLock
from clipforge.manager.recovery import (
    config_from_snapshot,
    plan_from_snapshot,
    prepare_resume,
    validate_saved_boundaries,
)
from clipforge.manager.scheduler import ClipResult, run_job
from clipforge.probe.ffprobe import run_ffprobe
from clipforge.probe.metadata import normalize
from clipforge.storage.db import _connect
from clipforge.storage.repo import (
    list_jobs,
    load_job,
    load_job_clips,
    set_job_priority,
    set_job_state,
)
from clipforge.storage.schema import init_schema
from clipforge.utils.hashing import fingerprint, fingerprints_match

_ACTIONS = ("list", "pause", "resume", "priority")
_PAUSABLE_STATES = {JobState.QUEUED.value, JobState.PROCESSING.value, JobState.PAUSED.value}
_TERMINAL_STATES = {
    JobState.COMPLETED.value,
    JobState.COMPLETED_WITH_ISSUES.value,
    JobState.CANCELLED.value,
    JobState.FAILED.value,
}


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


def _require_job(db_path: Path, job_id: int | None) -> dict[str, object]:
    if job_id is None:
        raise UsageError(
            what="missing job id",
            meaning="this queue action needs a job id",
            fix="run `clipforge queue list` and pass the id, e.g. `queue pause 3`",
        )
    job = load_job(db_path, job_id)
    if job is None:
        raise UsageError(
            what=f"job {job_id} not found",
            meaning="no job row exists with that id",
            fix="run `clipforge queue list` to see valid ids",
        )
    return job


def run(
    action: Annotated[
        str,
        typer.Argument(help="Action: list (default), pause, resume, or priority."),
    ] = "list",
    job_id: Annotated[
        int | None,
        typer.Argument(help="Job id for pause, resume, or priority."),
    ] = None,
    priority: Annotated[
        int | None,
        typer.Option("--priority", help="Priority value for the priority action."),
    ] = None,
) -> None:
    """List jobs, pause/resume work, and order pending jobs."""
    if action not in _ACTIONS:
        raise UsageError(
            what=f"unknown queue action: '{action}'",
            meaning="the queue accepts list, pause, resume, or priority",
            fix="e.g. `clipforge queue list` or `clipforge queue pause 3`",
        )

    db_path = _open_db()
    console = Console()

    if action == "list":
        _render_list(console, db_path)
        raise typer.Exit(code=ExitCode.SUCCESS.value)

    if action == "pause":
        job = _require_job(db_path, job_id)
        assert job_id is not None
        state = str(job["state"])
        if state in _TERMINAL_STATES:
            raise UsageError(
                what=f"cannot pause job {job_id} in state {state}",
                meaning="terminal jobs cannot be paused",
                fix="start a new job, or use `clipforge retry` for failed clips",
            )
        if state not in _PAUSABLE_STATES:
            raise UsageError(
                what=f"cannot pause job {job_id} in state {state}",
                meaning="only queued or processing jobs can be paused",
                fix="wait until the job starts, or cancel it",
            )
        if state == JobState.PAUSED.value:
            console.print(f"[yellow]Already paused:[/yellow] job {job_id}")
            raise typer.Exit(code=ExitCode.SUCCESS.value)
        if not set_job_state(db_path, job_id, JobState.PAUSED, expected=state):
            raise UsageError(what=f"job {job_id} changed state before pausing")
        console.print(
            f"[bold yellow]Paused:[/bold yellow] job {job_id}; "
            "the active clip finishes, the rest stay pending"
        )
        raise typer.Exit(code=ExitCode.SUCCESS.value)

    if action == "priority":
        if priority is None:
            raise UsageError(
                what="missing priority value",
                meaning="the priority action needs --priority N",
                fix="e.g. `clipforge queue priority 3 --priority 5`",
            )
        job = _require_job(db_path, job_id)
        assert job_id is not None
        set_job_priority(db_path, job_id, priority)
        console.print(
            f"[bold green]Priority set:[/bold green] job {job_id} -> {priority} "
            f"(was {job['priority']})"
        )
        raise typer.Exit(code=ExitCode.SUCCESS.value)

    # Re-read the state only after the output lock is held.
    job = _require_job(db_path, job_id)
    assert job_id is not None
    with JobLock(Path(cast(str, job["output_dir"]))):
        job = _require_job(db_path, job_id)
        state = str(job["state"])
        if state in _TERMINAL_STATES:
            console.print(
                f"[bold yellow]Already {state}:[/bold yellow] "
                f"{job['completed_clips']}/{job['total_clips']} clips"
            )
            raise typer.Exit(code=ExitCode.SUCCESS.value)
        if state not in {JobState.PAUSED.value, JobState.INTERRUPTED.value}:
            raise UsageError(
                what=f"cannot resume job {job_id} in state {state}",
                meaning="only paused or interrupted jobs can be resumed",
                fix="pause the job first, or use `clipforge retry` for failed clips",
            )
        _resume_job(console, db_path, job_id, job)


def _render_list(console: Console, db_path: Path) -> None:
    jobs = list_jobs(db_path)
    if not jobs:
        console.print("[yellow]No jobs.[/yellow]")
        return
    table = Table(title="Job queue")
    table.add_column("ID", justify="right")
    table.add_column("State")
    table.add_column("Priority", justify="right")
    table.add_column("Clips", justify="right")
    table.add_column("Input")
    table.add_column("Output")
    for job in jobs:
        input_path = Path(cast(str, job["input_path"]))
        table.add_row(
            str(job["id"]),
            str(job["state"]),
            str(job["priority"]),
            f"{job['completed_clips']}/{job['total_clips']}",
            input_path.name,
            str(job["output_dir"]),
        )
    console.print(table)


def _resume_job(
    console: Console,
    db_path: Path,
    job_id: int,
    job: dict[str, object],
) -> None:
    input_path = Path(cast(str, job["input_path"]))
    out_dir = Path(cast(str, job["output_dir"]))

    if not input_path.is_file():
        raise UsageError(
            what=f"input file not found: {input_path}",
            meaning="the job cannot resume without its source video",
            fix="restore the input file at the stored path, or start a new job",
        )

    # Fingerprint guard (RULE-26): refuse when the input changed under the job.
    stored = job.get("config_snapshot") or {}
    stored_fp = stored.get("input_fingerprint") if isinstance(stored, dict) else None
    if not fingerprints_match(stored_fp, fingerprint(input_path)):
        raise UsageError(
            what="input file changed since the job was created",
            meaning="the stored fingerprint does not match the current input file",
            fix="re-run `clipforge split` on the current input, or start a new job",
        )

    probe_data = normalize(run_ffprobe(input_path), input_path)
    config = config_from_snapshot(stored)
    config.paths.database = db_path
    plan = plan_from_snapshot(probe_data, stored, config)
    validate_saved_boundaries(plan, load_job_clips(db_path, job_id), total=job["total_clips"])
    prepare_resume(db_path, input_path, out_dir)

    def _on_done(result: ClipResult) -> None:
        if result.state.value == "COMPLETED":
            console.print(
                f"  [green]✓[/green] clip_{result.index:04d}.webm "
                f"({result.size_bytes / (1024 * 1024):.2f} MiB)"
            )
        else:
            console.print(
                f"  [red]✗[/red] clip_{result.index:04d}: "
                f"{result.state.value} - {result.error_message}"
            )

    job_result = run_job(
        plan=plan,
        probe=probe_data,
        config=config,
        output_dir=out_dir,
        db_path=db_path,
        job_id=job_id,
        on_clip_done=_on_done,
    )

    if job_result.state == JobState.COMPLETED:
        console.print(f"[bold green]Complete:[/bold green] job {job_id}")
        raise typer.Exit(code=ExitCode.SUCCESS.value)
    if job_result.state == JobState.COMPLETED_WITH_ISSUES:
        console.print(f"[bold yellow]Completed with issues:[/bold yellow] job {job_id}")
        raise typer.Exit(code=ExitCode.COMPLETED_WITH_ISSUES.value)
    if job_result.state == JobState.PAUSED:
        console.print(f"[bold yellow]Paused again:[/bold yellow] job {job_id}")
        raise typer.Exit(code=ExitCode.SUCCESS.value)
    if job_result.state == JobState.INTERRUPTED:
        raise typer.Exit(code=ExitCode.INTERRUPTED.value)
    raise typer.Exit(code=ExitCode.FATAL.value)
