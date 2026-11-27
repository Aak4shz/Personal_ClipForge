"""The ``retry`` command: re-run failed or review clips (Phase 11, FR-REP-01/02).

Resets the selected clips back to PENDING and re-runs the job loop so only the
unfinished work is re-encoded. Completed clips stay untouched (RULE-66).
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, cast

import typer
from rich.console import Console

from clipforge.cli.exit_codes import ExitCode
from clipforge.core.config import load_config
from clipforge.core.constants import ClipState, JobState
from clipforge.core.errors import UsageError
from clipforge.manager.scheduler import ClipResult, run_job
from clipforge.planner.plan import plan_job
from clipforge.probe.ffprobe import run_ffprobe
from clipforge.probe.metadata import normalize
from clipforge.storage.db import _connect
from clipforge.storage.repo import (
    job_exists,
    load_job,
    load_job_clips,
    update_clip_state,
)
from clipforge.storage.schema import init_schema
from clipforge.utils.hashing import fingerprint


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
) -> None:
    """Re-run failed or review clips; completed clips stay untouched."""
    console = Console()
    _validate_input(input_path)

    if not failed and not needs_review:
        raise UsageError(
            what="nothing to retry",
            meaning="pass --failed and/or --needs-review to select which clips to re-run",
            fix="e.g. `clipforge retry <input> --failed` or `--needs-review --profile best`",
        )

    out_dir = output or Path(f"./{input_path.stem}")

    cfg = load_config()
    db_path = cfg.paths.database
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = _connect(db_path)
    try:
        init_schema(conn)
    finally:
        conn.close()

    found = job_exists(db_path, input_path, out_dir)
    if found is None:
        raise UsageError(
            what=f"no job to retry for {input_path} -> {out_dir}",
            meaning="no clipforge job row exists for this input and output folder",
            fix="run `clipforge split <input> --output <out_dir>` first to create a job",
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
        JobState.COMPLETED_WITH_ISSUES.value,
        JobState.CANCELLED.value,
    }:
        _render_done(console, job, out_dir)
        raise typer.Exit(code=ExitCode.SUCCESS.value)

    # Fingerprint guard (RULE-26): refuse to retry if the input changed.
    stored = job.get("config_snapshot") or {}
    stored_fp = stored.get("input_fingerprint") if isinstance(stored, dict) else None
    current_fp = fingerprint(input_path)
    if stored_fp is not None and stored_fp != current_fp.get("sha256"):
        raise UsageError(
            what="input file changed since the job was created",
            meaning="the stored fingerprint does not match the current input file",
            fix="re-run `clipforge split` on the current input, or point "
            "--output at a different folder",
        )

    target_states: set[str] = set()
    if failed:
        target_states.add(ClipState.FAILED.value)
    if needs_review:
        target_states.add(ClipState.NEEDS_REVIEW.value)

    clips = load_job_clips(db_path, job_id)
    reset_count = 0
    for c in clips:
        if c["state"] in target_states:
            update_clip_state(db_path, job_id, cast(int, c["index"]), ClipState.PENDING)
            reset_count += 1

    if reset_count == 0:
        console.print(
            f"[bold yellow]Nothing to retry:[/bold yellow] no clips in "
            f"{', '.join(sorted(target_states))} state for job {job_id}"
        )
        raise typer.Exit(code=ExitCode.SUCCESS.value)

    console.print(
        f"[bold cyan]Retrying job {job_id}[/bold cyan] (was {state}) "
        f"in [green]{out_dir}[/green] — {reset_count} clip(s) re-queued"
    )

    ffprobe_res = run_ffprobe(input_path)
    probe_data = normalize(ffprobe_res, input_path)
    plan = plan_job(probe=probe_data, clip_duration_seconds=10.0)
    config = load_config()
    config.paths.database = db_path

    def _on_clip_start(idx: int, total: int) -> None:
        console.print(f"  Encoding clip {idx}/{total}...", end="\r")

    def _on_clip_done(res: ClipResult) -> None:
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
        on_clip_done=_on_clip_done,
    )

    if job_res.state == JobState.COMPLETED:
        console.print(
            f"\n[bold green]Complete:[/bold green] All {job_res.completed_clips} clips "
            f"published to [green]{out_dir}[/green]"
        )
        raise typer.Exit(code=ExitCode.SUCCESS.value)
    elif job_res.state == JobState.COMPLETED_WITH_ISSUES:
        console.print(
            f"\n[bold yellow]Completed with issues:[/bold yellow] "
            f"{job_res.completed_clips} completed, {job_res.failed_clips} failed"
        )
        raise typer.Exit(code=ExitCode.COMPLETED_WITH_ISSUES.value)
    elif job_res.state == JobState.INTERRUPTED:
        console.print("\n[bold yellow]Interrupted[/bold yellow]")
        raise typer.Exit(code=ExitCode.INTERRUPTED.value)
    else:
        console.print(f"\n[bold red]Job failed:[/bold red] 0/{job_res.total_clips} clips completed")
        raise typer.Exit(code=ExitCode.FATAL.value)


def _render_done(console: Console, job: dict[str, object], out_dir: Path) -> None:
    """Report that a terminal-state job is already finished."""
    console.print(
        f"[bold yellow]Already {job['state']}:[/bold yellow] "
        f"{job['completed_clips']}/{job['total_clips']} clips in [green]{out_dir}[/green]"
    )
