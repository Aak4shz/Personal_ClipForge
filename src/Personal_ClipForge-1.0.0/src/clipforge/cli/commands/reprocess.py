"""The ``reprocess`` command: re-encode selected clips (Phase 11, FR-REP-03/04).

Re-encodes specific clips by index (--clip N or --clips A-B). Completed clips
require --force (RULE-66: completed clips only via explicit reprocess). Safe
replace: the new clip is written to a .part, verified, then atomically
published over the old file.
"""

from __future__ import annotations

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
from clipforge.probe.ffprobe import run_ffprobe
from clipforge.probe.metadata import normalize
from clipforge.reporting.summary import render_terminal_summary
from clipforge.storage.db import _connect
from clipforge.storage.repo import (
    append_attempt,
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


def _parse_indices(spec: str) -> list[int]:
    """Parse an index spec like '3' or '2-5' into a sorted list of 1-based indices."""
    parts = spec.split("-")
    if len(parts) == 1:
        return [int(parts[0])]
    if len(parts) == 2:
        start, end = int(parts[0]), int(parts[1])
        if start > end:
            raise UsageError(
                what=f"invalid clip range: {spec}",
                meaning="the start of the range is after the end",
                fix="use --clips A-B with A <= B",
            )
        return list(range(start, end + 1))
    raise UsageError(
        what=f"invalid clip spec: {spec}",
        meaning="expected a single index (--clip 3) or a range (--clips 2-5)",
        fix="pass --clip N or --clips A-B",
    )


def run(
    input_path: Annotated[
        Path,
        typer.Argument(help="Path to the video file whose clips to reprocess."),
    ],
    output: Annotated[
        Path | None,
        typer.Option(
            "--output",
            "-o",
            help="Output directory of the job to reprocess (default: ./<video_name>/).",
        ),
    ] = None,
    clip: Annotated[
        str | None,
        typer.Option(
            "--clip",
            help="Single 1-based clip index to reprocess (e.g. --clip 3).",
        ),
    ] = None,
    clips: Annotated[
        str | None,
        typer.Option(
            "--clips",
            help="Range of 1-based clip indices to reprocess (e.g. --clips 2-5).",
        ),
    ] = None,
    force: Annotated[
        bool,
        typer.Option(
            "--force",
            help="Allow reprocessing clips that are already COMPLETED (RULE-66).",
        ),
    ] = False,
) -> None:
    """Re-encode selected clips by index, safe-replacing through a .part file."""
    console = Console()
    _validate_input(input_path)

    if clip is None and clips is None:
        raise UsageError(
            what="no clips selected",
            meaning="pass --clip N or --clips A-B to choose which clips to reprocess",
            fix="e.g. `clipforge reprocess <input> --clip 3` or `--clips 2-5`",
        )
    if clip is not None and clips is not None:
        raise UsageError(
            what="cannot use both --clip and --clips",
            meaning="pick one selection style per invocation",
            fix="use either --clip N or --clips A-B",
        )

    spec = clip if clip is not None else clips
    assert spec is not None
    wanted = _parse_indices(spec)

    out_dir = output or Path(f"./{input_path.stem}")

    cfg = load_cli_config()
    db_path = cfg.paths.database
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = _connect(db_path)
    try:
        init_schema(conn)
    finally:
        conn.close()

    with JobLock(out_dir):
        found = job_exists(db_path, input_path, out_dir)
        if found is None:
            raise UsageError(
                what=f"no job to reprocess for {input_path} -> {out_dir}",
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

        # Fingerprint guard (RULE-26)
        stored = job.get("config_snapshot") or {}
        stored_fp = stored.get("input_fingerprint") if isinstance(stored, dict) else None
        current_fp = fingerprint(input_path)
        if not fingerprints_match(stored_fp, current_fp):
            raise UsageError(
                what="input file changed since the job was created",
                meaning="the stored fingerprint does not match the current input file",
                fix="re-run `clipforge split` on the current input, or point "
                "--output at a different folder",
            )

        clips_rows = load_job_clips(db_path, job_id)
        by_index = {cast(int, c["index"]): c for c in clips_rows}

        missing = [i for i in wanted if i not in by_index]
        if missing:
            raise UsageError(
                what=f"clip(s) not found in job {job_id}: {missing}",
                meaning=f"the job only has clips {sorted(by_index)}",
                fix="check the clip index; run `clipforge status <input>` to list clips",
            )

        # RULE-66: completed clips need --force to be reprocessed.
        to_reprocess: list[int] = []
        for i in wanted:
            c = by_index[i]
            if c["state"] == ClipState.COMPLETED.value and not force:
                console.print(
                    f"[yellow]skip[/yellow] clip {i} is COMPLETED; pass --force to reprocess it"
                )
                continue
            to_reprocess.append(i)

        if not to_reprocess:
            console.print("[bold yellow]Nothing to reprocess.[/bold yellow]")
            raise typer.Exit(code=ExitCode.SUCCESS.value)

        console.print(
            f"[bold cyan]Reprocessing job {job_id}[/bold cyan] (was {state}) "
            f"in [green]{out_dir}[/green] — {len(to_reprocess)} clip(s): {to_reprocess}"
        )

        ffprobe_res = run_ffprobe(input_path)
        probe_data = normalize(ffprobe_res, input_path)
        config = config_from_snapshot(stored)
        config.paths.database = db_path
        plan = plan_from_snapshot(probe_data, stored, config)
        validate_saved_boundaries(plan, clips_rows, total=job["total_clips"])
        recover_publications(out_dir, clips_rows)
        requeue_clips(db_path, job_id, state, to_reprocess)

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

        # Record a reprocess attempt history row per affected clip (RULE-24 append-only).
        after = {cast(int, row["index"]): row for row in load_job_clips(db_path, job_id)}
        attempt_no = 1
        for i in to_reprocess:
            row = after.get(i)
            size = cast(int, row["size_bytes"]) if row and row["size_bytes"] is not None else 0
            result = "success" if row and row["state"] == ClipState.COMPLETED.value else "failed"
            append_attempt(
                db_path,
                job_id,
                i,
                attempt_no,
                "reprocess",
                result,
                size_bytes=size,
            )
            attempt_no += 1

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
