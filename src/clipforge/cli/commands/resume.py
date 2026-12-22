"""The ``resume`` command: continue an interrupted job exactly where it stopped (Phase 9).

Loads the existing job row, verifies the input fingerprint matches, resets missing
or in-flight clips back to ``PENDING`` (completed clips stay untouched per RULE-66),
then continues the encode loop. ``FAILED`` clips stay out until Phase 11's explicit
retry.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, cast

import typer
from rich.console import Console

from clipforge.cli.options import load_cli_config
from clipforge.core.constants import ClipState, ExitCode, JobState
from clipforge.core.errors import UsageError
from clipforge.manager.locks import JobLock
from clipforge.manager.recovery import (
    config_from_snapshot,
    plan_from_snapshot,
    prepare_resume,
    recover_publications,
    unverified_published_clips,
    validate_saved_boundaries,
)
from clipforge.manager.scheduler import ClipResult, run_job
from clipforge.monitoring.dashboard import Dashboard
from clipforge.probe.ffprobe import run_ffprobe
from clipforge.probe.metadata import normalize
from clipforge.reporting.summary import render_terminal_summary
from clipforge.storage.db import _connect
from clipforge.storage.repo import job_exists, load_job, load_job_clips
from clipforge.storage.schema import init_schema
from clipforge.utils.hashing import source_matches
from clipforge.utils.paths import open_regular_file


def run(
    input_path: Annotated[
        Path,
        typer.Argument(help="Path to the video file whose interrupted job to resume."),
    ],
    output: Annotated[
        Path | None,
        typer.Option(
            "--output",
            "-o",
            help="Output directory of the job to resume (default: ./<video_name>/).",
        ),
    ] = None,
    deep_verify: Annotated[
        bool,
        typer.Option(
            "--deep-verify",
            help="Run a full decode pass on completed clips before resuming.",
        ),
    ] = False,
    json_progress: Annotated[
        bool,
        typer.Option("--json-progress", help="Emit machine-readable clip progress."),
    ] = False,
) -> None:
    """Continue an interrupted job, re-encoding only what still needs it."""
    console = Console()
    _validate_input_file(input_path)

    out_dir = output or Path(f"./{input_path.stem}")

    cfg = load_cli_config()
    db_path = cfg.paths.database
    conn = _connect(db_path)
    try:
        init_schema(conn)
    finally:
        conn.close()

    with JobLock(out_dir):
        # Duplicate detection: same input + output folder => an existing job.
        found = job_exists(db_path, input_path, out_dir)
        if found is None:
            raise UsageError(
                what=f"no job to resume for {input_path} -> {out_dir}",
                meaning="no clipforge job row exists for this input and output folder",
                fix="open Jobs and choose the saved job with the matching output folder",
            )
        job_id, state = found

        job = load_job(db_path, job_id)
        if job is None:
            raise UsageError(
                what=f"job {job_id} row missing from database",
                meaning="the job row referenced by the duplicate check could not be loaded",
                fix=f"check the database file at {db_path} is intact",
            )

        terminal = state in {
            JobState.COMPLETED.value,
            JobState.COMPLETED_WITH_ISSUES.value,
            JobState.CANCELLED.value,
            JobState.FAILED.value,
        }
        if state != JobState.CANCELLED.value and (terminal or deep_verify):
            clips = load_job_clips(db_path, job_id)
            recover_publications(out_dir, clips)
            if deep_verify:
                _deep_verify_completed(out_dir, clips)
            if terminal:
                invalid = unverified_published_clips(out_dir, clips)
                if invalid:
                    for clip in invalid:
                        console.print(
                            f"Clip {clip['index']} cannot be verified against its stored SHA-256."
                        )
                    raise typer.Exit(code=ExitCode.COMPLETED_WITH_ISSUES.value)
        if terminal:
            _render_done(console, job, out_dir)
            raise typer.Exit(code=ExitCode.SUCCESS.value)

        stored = job.get("config_snapshot") or {}
        stored_fp = stored.get("input_fingerprint") if isinstance(stored, dict) else None
        if not source_matches(input_path, stored_fp):
            raise UsageError(
                what="input file changed since the job was created",
                meaning="the stored fingerprint does not match the current input file",
                fix="start a new split in a different output folder",
            )

        probe_data = normalize(run_ffprobe(input_path), input_path)
        config = config_from_snapshot(stored)
        config.paths.database = db_path
        plan = plan_from_snapshot(probe_data, stored, config)
        clips = load_job_clips(db_path, job_id)
        validate_saved_boundaries(plan, clips, total=job["total_clips"])
        job_id, pending = prepare_resume(db_path, input_path, out_dir)
        remaining = len(pending) + plan.clip_count - len(clips)
        _render_resume_start(console, job_id, state, remaining, out_dir)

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


def _validate_input_file(input_path: Path) -> None:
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


def _render_done(console: Console, job: dict[str, object], out_dir: Path) -> None:
    """Report that a terminal-state job is already finished."""
    console.print(
        f"[bold yellow]Already {job['state']}:[/bold yellow] "
        f"{job['completed_clips']}/{job['total_clips']} clips in [green]{out_dir}[/green]"
    )


def _render_resume_start(
    console: Console, job_id: int, prior_state: str, pending: int, out_dir: Path
) -> None:
    """Report that a resume is beginning."""
    console.print(
        f"[bold cyan]Resuming job {job_id}[/bold cyan] (was {prior_state}) "
        f"in [green]{out_dir}[/green] — {pending} clip(s) still need encoding"
    )


def _deep_verify_completed(out_dir: Path, clips: list[dict[str, object]]) -> None:
    """Require each published DB row to match its manifest and decode cleanly."""
    from clipforge.cli.commands.verify import clip_issues
    from clipforge.storage.manifest import manifest_clips, read_manifest

    try:
        rows = manifest_clips(read_manifest(out_dir))
    except ValueError as exc:
        raise UsageError(
            what="cannot deep verify completed clips",
            meaning=str(exc),
            fix="restore manifest.json before verifying completed clips",
        ) from exc
    for clip in clips:
        if clip["state"] not in {ClipState.COMPLETED.value, ClipState.NEEDS_REVIEW.value}:
            continue
        index = cast(int, clip["index"])
        if index not in rows or rows[index].get("state") != clip["state"]:
            issues = ["published clip has no matching manifest record"]
        else:
            issues = clip_issues(out_dir, clip, rows[index], deep=True)
        if issues:
            raise UsageError(
                what=f"deep verification failed for clip {index}",
                meaning="; ".join(issues),
                fix="restore the clip and manifest or resume without --deep-verify",
            )
