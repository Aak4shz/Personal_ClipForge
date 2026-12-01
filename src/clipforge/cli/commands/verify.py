"""The ``verify`` command: whole-job integrity check (Phase 11, FR-REP-05/06).

Compares manifest, database, and on-disk files; reports agreement or lists
mismatches. With --deep, runs a full decode pass on every completed clip.
A damaged database can be rebuilt from the manifest and files.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, cast

import typer
from rich.console import Console
from rich.table import Table

from clipforge.cli.exit_codes import ExitCode
from clipforge.cli.options import load_cli_config
from clipforge.core.constants import ClipState, JobState
from clipforge.core.errors import UsageError
from clipforge.encoding.verify import verify_clip
from clipforge.storage.db import _connect
from clipforge.storage.manifest import read_manifest
from clipforge.storage.repo import (
    insert_clip,
    job_exists,
    load_job,
    load_job_clips,
    set_job_counts,
    set_job_state,
    update_clip_state,
)
from clipforge.storage.schema import init_schema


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
        typer.Argument(help="Path to the video file whose job to verify."),
    ],
    output: Annotated[
        Path | None,
        typer.Option(
            "--output",
            "-o",
            help="Output directory of the job to verify (default: ./<video_name>/).",
        ),
    ] = None,
    deep: Annotated[
        bool,
        typer.Option(
            "--deep",
            help="Run a full decode pass on every completed clip.",
        ),
    ] = False,
    rebuild: Annotated[
        bool,
        typer.Option(
            "--rebuild",
            help="Rebuild a damaged database from the manifest and on-disk files.",
        ),
    ] = False,
) -> None:
    """Verify a finished job against manifest, database, and disk reality."""
    console = Console()
    _validate_input(input_path)

    out_dir = output or Path(f"./{input_path.stem}")

    cfg = load_cli_config()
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
            what=f"no job to verify for {input_path} -> {out_dir}",
            meaning="no clipforge job row exists for this input and output folder",
            fix="run `clipforge split <input> --output <out_dir>` first to create a job",
        )
    job_id, _state = found

    job = load_job(db_path, job_id)
    if job is None:
        raise UsageError(
            what=f"job {job_id} row missing from database",
            meaning="the job row referenced by the duplicate check could not be loaded",
            fix=f"check the database file at {db_path} is intact",
        )

    manifest = read_manifest(out_dir)

    if rebuild:
        if manifest is None:
            raise UsageError(
                what="cannot rebuild: no manifest on disk",
                meaning="there is no manifest.json in the output folder to rebuild from",
                fix="run verify without --rebuild, or restore the manifest first",
            )
        _rebuild_from_manifest(console, db_path, job_id, job, manifest, out_dir)
        raise typer.Exit(code=ExitCode.SUCCESS.value)

    mismatches = _compare(console, db_path, job_id, job, manifest, out_dir, deep)

    if mismatches:
        console.print(
            f"\n[bold red]Verify found {len(mismatches)} mismatch(es).[/bold red] "
            "Run `clipforge verify --rebuild <input>` to rebuild the database from disk."
        )
        raise typer.Exit(code=ExitCode.COMPLETED_WITH_ISSUES.value)

    console.print(
        f"\n[bold green]Verify OK:[/bold green] job {job_id} agrees across "
        f"manifest, database, and disk ({job['completed_clips']}/{job['total_clips']} clips)."
    )
    raise typer.Exit(code=ExitCode.SUCCESS.value)


def _compare(
    console: Console,
    db_path: Path,
    job_id: int,
    job: dict[str, object],
    manifest: dict[str, object] | None,
    out_dir: Path,
    deep: bool,
) -> list[dict[str, object]]:
    """Compare job state across database, manifest, and disk. Returns mismatches."""
    mismatches: list[dict[str, object]] = []

    clips = load_job_clips(db_path, job_id)
    db_by_index = {cast(int, c["index"]): c for c in clips}

    table = Table(title="Verify results", show_lines=False)
    table.add_column("clip")
    table.add_column("db state")
    table.add_column("disk")
    table.add_column("match")

    total = cast(int, job["total_clips"]) if job["total_clips"] is not None else len(clips)

    for i in range(1, total + 1):
        db_row = db_by_index.get(i)
        db_state = db_row["state"] if db_row else "missing"
        disk_path = out_dir / f"clip_{i:04d}.webm"
        disk_exists = disk_path.is_file()
        disk_size = disk_path.stat().st_size if disk_exists else 0

        manifest_row = None
        if manifest is not None:
            for m in cast_list(manifest.get("clips", [])):
                if cast(int, m["index"]) == i:
                    manifest_row = m
                    break

        manifest_state = manifest_row["state"] if manifest_row else "missing"

        # Decide match: db state and disk presence should agree for COMPLETED.
        match = True
        reasons: list[str] = []

        if db_row:
            if db_state == ClipState.COMPLETED.value:
                if not disk_exists:
                    match = False
                    reasons.append("db says COMPLETED but file missing on disk")
                elif db_row["size_bytes"] is not None:
                    db_size = cast(int, db_row["size_bytes"])
                    if disk_size != db_size:
                        match = False
                        reasons.append(f"size mismatch: db {db_size} vs disk {disk_size}")
            elif disk_exists and db_state not in {
                ClipState.NEEDS_REVIEW.value,
                ClipState.FAILED.value,
                ClipState.FAILED_SIZE.value,
                ClipState.FAILED_LIMIT.value,
            }:
                # A terminal non-completed state with a file on disk is OK
                # (NEEDS_REVIEW keeps the file)
                match = False
                reasons.append(f"file on disk but db state is {db_state}")

        if manifest_row and manifest_state != db_state:
            match = False
            reasons.append(f"manifest state {manifest_state} != db state {db_state}")

        if deep and disk_exists and db_state == ClipState.COMPLETED.value:
            v = verify_clip(disk_path)
            if not v.valid:
                match = False
                reasons.append(f"deep verify failed: {'; '.join(v.errors)}")

        status = "OK" if match else "MISMATCH"
        if not match:
            mismatches.append(
                {
                    "index": i,
                    "db_state": db_state,
                    "manifest_state": manifest_state,
                    "disk_exists": disk_exists,
                    "reasons": reasons,
                }
            )

        table.add_row(
            str(i),
            str(db_state),
            f"{'yes' if disk_exists else 'no'} ({disk_size:,} B)",
            f"[{'green' if match else 'red'}]{status}[/{'green' if match else 'red'}]",
        )

    console.print(table)
    return mismatches


def _rebuild_from_manifest(
    console: Console,
    db_path: Path,
    job_id: int,
    job: dict[str, object],
    manifest: dict[str, object],
    out_dir: Path,
) -> None:
    """Rebuild clip rows from the manifest and on-disk files (repair path)."""
    console.print(f"[bold cyan]Rebuilding job {job_id} from manifest and disk.[/bold cyan]")

    clips = load_job_clips(db_path, job_id)
    db_by_index = {cast(int, c["index"]): c for c in clips}

    repaired = 0
    for m in cast_list(manifest.get("clips", [])):
        i = cast(int, m["index"])
        state = str(m.get("state", "UNKNOWN"))
        path = m.get("path")

        p = Path(cast(str, path)) if path else None
        if p is not None:
            disk_ok = p.is_file()
            disk_size = p.stat().st_size if disk_ok else 0
        else:
            disk_ok = False
            disk_size = 0

        # Map manifest state to a valid clip state; unknown -> NEEDS_REVIEW
        try:
            clip_state = ClipState(state)
        except ValueError:
            clip_state = ClipState.NEEDS_REVIEW

        # If the file is gone, the clip cannot be COMPLETED
        if clip_state == ClipState.COMPLETED and not disk_ok:
            clip_state = ClipState.FAILED

        db_row = db_by_index.get(i)
        if db_row is None:
            # Insert a new clip row (should be rare in a rebuild)
            insert_clip(db_path, job_id, i, 0, 0)
            repaired += 1

        update_clip_state(
            db_path,
            job_id,
            i,
            clip_state,
            output_path=Path(cast(str, path)) if path else None,
            size_bytes=disk_size if disk_ok else 0,
        )
        repaired += 1

    # Recompute job counters
    completed = sum(
        1 for m in cast_list(manifest.get("clips", [])) if str(m.get("state")) == "COMPLETED"
    )
    total = len(cast_list(manifest.get("clips", [])))
    new_state = JobState.COMPLETED_WITH_ISSUES if completed < total else JobState.COMPLETED
    set_job_state(db_path, job_id, new_state)
    set_job_counts(db_path, job_id, total, completed, total - completed, 0)

    console.print(
        f"[bold green]Rebuilt:[/bold green] {repaired} clip row(s) reconciled from manifest."
    )


def cast_list(value: object) -> list[dict[str, object]]:
    """Return the value as a list of dicts (manifest rows come back as list)."""
    return list(value) if isinstance(value, list) else []
