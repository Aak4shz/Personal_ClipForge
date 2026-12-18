"""The ``retry`` command: re-run failed or review clips (Phase 11, FR-REP-01/02).

Resets the selected clips back to PENDING and re-runs the job loop so only the
unfinished work is re-encoded. Completed clips stay untouched (RULE-66).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, cast

import typer
from rich.console import Console

from clipforge.cli.exit_codes import ExitCode
from clipforge.cli.options import load_cli_config
from clipforge.core.constants import ClipState, JobState
from clipforge.core.errors import UsageError
from clipforge.manager.locks import JobLock
from clipforge.manager.recovery import (
    config_from_snapshot,
    plan_from_snapshot,
    recover_publications,
    validate_saved_boundaries,
)
from clipforge.manager.scheduler import ClipResult, run_job
from clipforge.monitoring.dashboard import Dashboard
from clipforge.probe.ffprobe import run_ffprobe
from clipforge.probe.metadata import normalize
from clipforge.reporting.summary import render_terminal_summary
from clipforge.storage.db import _connect
from clipforge.storage.repo import (
    job_exists,
    load_job,
    load_job_clips,
    requeue_clips,
)
from clipforge.storage.schema import init_schema
from clipforge.utils.hashing import fingerprint, fingerprints_match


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
        input_path.open("rb").close()
    except OSError as exc:
        raise UsageError(
            what=f"cannot read input file: {input_path}",
            meaning=str(exc),
            fix="check file permissions; run as a user with read access",
        ) from exc


def run(
    ctx: typer.Context,
    input_path: Annotated[
        Path,
        typer.Argument(help="Path to the video file whose failed clips to retry."),
    ],
    output: Annotated[
        Path | None,
        typer.Option(
            "--output",
            "-o",
            help="Output directory of the job to retry (default: ./<video_name>/).",
        ),
    ] = None,
    failed: Annotated[
        bool,
        typer.Option(
            "--failed",
            help="Re-run only clips in a FAILED state.",
        ),
    ] = False,
    needs_review: Annotated[
        bool,
        typer.Option(
            "--needs-review",
            help="Re-run clips in a NEEDS_REVIEW state.",
        ),
    ] = False,
    profile: Annotated[
        str,
        typer.Option(
            "--profile",
            help="Encoding profile to use for re-encode (fast, balanced, best).",
        ),
    ] = "balanced",
    json_progress: Annotated[
        bool,
        typer.Option("--json-progress", help="Emit machine-readable clip progress."),
    ] = False,
) -> None:
    """Re-run failed or review clips; completed clips stay untouched."""
    console = Console()
    _validate_input(input_path)

    if not failed and not needs_review:
        raise UsageError(
            what="nothing to retry",
            meaning="pass --failed and/or --needs-review to select which clips to re-run",
            fix="e.g. `psclip retry <input> --failed` or `--needs-review --profile best`",
        )

    if profile not in ("fast", "balanced", "best"):
        raise UsageError(
            what=f"invalid profile: '{profile}'",
            meaning="profile must be 'fast', 'balanced', or 'best'",
            fix="use --profile fast, --profile balanced, or --profile best",
        )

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
                what=f"no job to retry for {input_path} -> {out_dir}",
                meaning="no clipforge job row exists for this input and output folder",
                fix="run `psclip split <input> --output <out_dir>` first to create a job",
            )
        job_id, state = found

        job = load_job(db_path, job_id)
        if job is None:
            raise UsageError(
                what=f"job {job_id} row missing from database",
                meaning="the job row referenced by the duplicate check could not be loaded",
                fix=f"check the database file at {db_path} is intact",
            )

        if state in {
            JobState.COMPLETED.value,
            JobState.CANCELLED.value,
        }:
            _render_done(console, job, out_dir)
            raise typer.Exit(code=ExitCode.SUCCESS.value)

        # Fingerprint guard (RULE-26): refuse to retry if the input changed.
        stored = job.get("config_snapshot") or {}
        stored_fp = stored.get("input_fingerprint") if isinstance(stored, dict) else None
        current_fp = fingerprint(input_path)
        if not fingerprints_match(stored_fp, current_fp):
            raise UsageError(
                what="input file changed since the job was created",
                meaning="the stored fingerprint does not match the current input file",
                fix="re-run `psclip split` on the current input, or point "
                "--output at a different folder",
            )

        target_states: set[str] = set()
        if failed:
            target_states.update(
                {ClipState.FAILED.value, ClipState.FAILED_SIZE.value, ClipState.FAILED_LIMIT.value}
            )
        if needs_review:
            target_states.add(ClipState.NEEDS_REVIEW.value)

        clips = load_job_clips(db_path, job_id)
        selected = [cast(int, c["index"]) for c in clips if c["state"] in target_states]
        if not selected:
            console.print(
                f"[bold yellow]Nothing to retry:[/bold yellow] no clips in "
                f"{', '.join(sorted(target_states))} state for job {job_id}"
            )
            raise typer.Exit(code=ExitCode.SUCCESS.value)

        ffprobe_res = run_ffprobe(input_path)
        probe_data = normalize(ffprobe_res, input_path)
        src = ctx.get_parameter_source("profile")
        overrides = (
            {"output.profile": profile}
            if src is not None and getattr(src, "name", None) == "COMMANDLINE"
            else None
        )
        config = config_from_snapshot(stored, overrides=overrides)
        config.paths.database = db_path
        plan = plan_from_snapshot(probe_data, stored, config)

        validate_saved_boundaries(plan, clips, total=job["total_clips"])
        recover_publications(out_dir, clips)
        requeue_clips(db_path, job_id, state, selected)

        console.print(
            f"[bold cyan]Retrying job {job_id}[/bold cyan] (was {state}) "
            f"in [green]{out_dir}[/green] — {len(selected)} clip(s) re-queued"
        )

        dashboard = Dashboard(
            console,
            plan.clip_count,
            enabled=json_progress,
            json_progress=True,
            clip_duration_seconds=plan.clip_duration_us / 1_000_000,
        )
        dashboard.start()

        def _on_clip_start(idx: int, total: int) -> None:
            if json_progress:
                dashboard.on_clip_start(idx, total)
                return
            console.print(f"  Encoding clip {idx}/{total}...", end="\r")

        def _on_clip_done(res: ClipResult) -> None:
            if json_progress:
                dashboard.on_clip_done(
                    res.index,
                    res.state.value,
                    res.size_bytes,
                    res.error_message,
                )
                return
            if res.state == ClipState.COMPLETED:
                size_mib = res.size_bytes / (1024 * 1024)
                console.print(f"  [green]✓[/green] clip_{res.index:04d}.webm ({size_mib:.2f} MiB)")
            else:
                console.print(
                    f"  [red]✗[/red] clip_{res.index:04d}: {res.state.value} - {res.error_message}"
                )

        job_res = run_job(
            plan=plan,
            probe=probe_data,
            config=config,
            output_dir=out_dir,
            db_path=db_path,
            job_id=job_id,
            on_clip_start=_on_clip_start,
            on_clip_progress=dashboard.on_clip_progress,
            on_clip_phase=dashboard.on_clip_phase,
            on_job_started=dashboard.on_job_started,
            on_clip_done=_on_clip_done,
        )

        if json_progress:
            typer.echo(
                json.dumps(
                    {
                        "event": "end",
                        "total_clips": job_res.total_clips,
                        "completed": job_res.completed_clips,
                        "failed": job_res.failed_clips,
                        "review": job_res.review_clips,
                        "state": job_res.state.value,
                    }
                )
            )
        else:
            render_terminal_summary(
                console,
                input_path=input_path,
                output_dir=out_dir,
                state=job_res.state,
                total_clips=job_res.total_clips,
                completed_clips=job_res.completed_clips,
                failed_clips=job_res.failed_clips,
                review_clips=job_res.review_clips,
            )
        if job_res.state == JobState.COMPLETED:
            raise typer.Exit(code=ExitCode.SUCCESS.value)
        elif job_res.state == JobState.COMPLETED_WITH_ISSUES:
            raise typer.Exit(code=ExitCode.COMPLETED_WITH_ISSUES.value)
        elif job_res.state == JobState.INTERRUPTED:
            raise typer.Exit(code=ExitCode.INTERRUPTED.value)
        else:
            raise typer.Exit(code=ExitCode.FATAL.value)


def _render_done(console: Console, job: dict[str, object], out_dir: Path) -> None:
    """Report that a terminal-state job is already finished."""
    console.print(
        f"[bold yellow]Already {job['state']}:[/bold yellow] "
        f"{job['completed_clips']}/{job['total_clips']} clips in [green]{out_dir}[/green]"
    )
