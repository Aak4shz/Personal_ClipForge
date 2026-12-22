"""The ``verify`` command: whole-job integrity check (Phase 11, FR-REP-05/06).

Compares manifest, database, and on-disk files; reports agreement or lists
mismatches. With --deep, runs a full decode pass on every completed clip.
A damaged database can be rebuilt from the manifest and files.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import tempfile
import time
from pathlib import Path
from typing import Annotated, cast

import typer
from rich.console import Console
from rich.table import Table

from clipforge.cli.exit_codes import ExitCode
from clipforge.cli.options import load_cli_config
from clipforge.core.constants import MAX_CLIP_SIZE_BYTES, ClipState, JobState
from clipforge.core.errors import UsageError
from clipforge.encoding.verify import deep_verify_clip
from clipforge.manager.locks import JobLock
from clipforge.storage.db import _connect, transaction
from clipforge.storage.job_metadata import METADATA_VERSION
from clipforge.storage.manifest import manifest_clips, read_manifest
from clipforge.storage.repo import job_exists, jobs_at_output, load_job, load_job_clips
from clipforge.storage.schema import init_schema
from clipforge.utils.atomic import atomic_publish, atomic_write_json
from clipforge.utils.hashing import fingerprint, sha256_file, source_matches
from clipforge.utils.paths import (
    ensure_private_dir,
    open_regular_file,
)

_PUBLISHED = {ClipState.COMPLETED.value, ClipState.NEEDS_REVIEW.value}
_FAILED = {ClipState.FAILED.value, ClipState.FAILED_LIMIT.value, ClipState.FAILED_SIZE.value}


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
    json_progress: Annotated[
        bool,
        typer.Option("--json-progress", help="Emit machine-readable clip progress."),
    ] = False,
) -> None:
    """Verify a finished job against manifest, database, and disk reality."""
    console = Console()
    _validate_input(input_path)

    out_dir = (output or Path(f"./{input_path.stem}")).resolve()
    db_path = load_cli_config().paths.database
    if not out_dir.is_dir():
        raise UsageError(what=f"output directory does not exist: {out_dir}")

    with JobLock(out_dir):
        manifest = read_manifest(out_dir)
        if rebuild:
            if manifest is None:
                raise UsageError(
                    what="cannot rebuild: no readable manifest on disk",
                    fix="restore manifest.json before rebuilding",
                )
            try:
                db_parent = ensure_private_dir(db_path.parent)
                # Jobs with different output folders can still repair the same database.
                with JobLock(db_parent / f".{db_path.name}.rebuild"):
                    _rebuild_from_manifest(
                        console, db_path, input_path.resolve(), manifest, out_dir, deep=deep
                    )
            except (ValueError, OSError, sqlite3.DatabaseError) as exc:
                raise UsageError(what="database rebuild failed", meaning=str(exc)) from exc
            raise typer.Exit(code=ExitCode.SUCCESS.value)

        if not db_path.is_file():
            raise UsageError(what="database not found", fix="use verify --rebuild")
        try:
            conn = _connect(db_path)
            try:
                init_schema(conn)
            finally:
                conn.close()
            found = job_exists(db_path, input_path, out_dir)
            job = load_job(db_path, found[0]) if found else None
        except sqlite3.DatabaseError as exc:
            raise UsageError(
                what="cannot read the job database", meaning=str(exc), fix="use verify --rebuild"
            ) from exc
        if found is None or job is None:
            raise UsageError(
                what=f"no job to verify for {input_path} -> {out_dir}",
                fix="use verify --rebuild if the output folder has a manifest",
            )

        if _compare(console, db_path, found[0], job, manifest, out_dir, deep, json_progress):
            console.print("[bold red]Verify found mismatches.[/bold red]")
            raise typer.Exit(code=ExitCode.COMPLETED_WITH_ISSUES.value)

        console.print(
            f"[bold green]Verify OK:[/bold green] job {found[0]} agrees across "
            f"manifest, database, and disk ({job['completed_clips']}/{job['total_clips']} clips)."
        )
        raise typer.Exit(code=ExitCode.SUCCESS.value)


def clip_issues(
    out_dir: Path,
    clip: dict[str, object],
    manifest_clip: dict[str, object],
    *,
    deep: bool = False,
    total: int = 0,
) -> list[str]:
    """Check a published file against both size records and its manifest hash."""
    index = cast(int, clip["index"])
    stored_path = manifest_clip.get("path") or clip.get("output_path")
    name = Path(stored_path).name if isinstance(stored_path, str) else ""
    if name:
        digits = name.removeprefix("clip_").removesuffix(".webm")
        if (
            not digits.isascii()
            or not digits.isdecimal()
            or len(digits) > 20
            or int(digits) != index
            or name != f"clip_{digits}.webm"
        ):
            return ["recorded clip name does not match its index"]
        db_path = clip.get("output_path")
        if isinstance(db_path, str) and Path(db_path).name != name:
            return ["manifest and database clip names differ"]
    else:
        name = f"clip_{index:0{max(4, len(str(total)))}d}.webm"
    path = out_dir / name
    try:
        if path.is_symlink() or not path.is_file():
            return ["published file is missing or is a symbolic link"]
        size = path.stat().st_size
        if not 0 < size <= MAX_CLIP_SIZE_BYTES:
            return ["published file size is outside the allowed range"]
        for expected in (clip.get("size_bytes"), manifest_clip.get("size_bytes")):
            if expected is not None and expected != size:
                return [f"size mismatch: recorded {expected}, found {size}"]
        hashes = [h for h in (clip.get("sha256"), manifest_clip.get("sha256")) if h is not None]
        if hashes:
            digest = sha256_file(path)
            if any(h != digest for h in hashes):
                return ["SHA-256 mismatch"]
        if deep:
            return deep_verify_clip(path).errors
    except OSError as exc:
        return [f"cannot inspect published file: {exc}"]
    return []


def _compare(
    console: Console,
    db_path: Path,
    job_id: int,
    job: dict[str, object],
    manifest: dict[str, object] | None,
    out_dir: Path,
    deep: bool,
    json_progress: bool = False,
) -> bool:
    try:
        manifest_rows = manifest_clips(manifest)
    except ValueError as exc:
        console.print(f"[red]MISMATCH[/red] {exc}", highlight=False)
        return True

    db_rows = {cast(int, c["index"]): c for c in load_job_clips(db_path, job_id)}
    total = cast(int, job["total_clips"])
    width = max(4, len(str(total)))
    files: dict[int, list[str]] = {}
    for path in sorted(out_dir.glob("clip_*.webm")):
        digits = path.stem.removeprefix("clip_")
        if digits.isascii() and digits.isdecimal() and len(digits) <= 20:
            files.setdefault(int(digits), []).append(path.name)
    mismatch = False
    if manifest is not None and (
        manifest.get("job_id") != job_id
        or any(
            manifest.get(key) not in (None, job.get(key))
            for key in ("state", "total_clips", "completed_clips", "failed_clips", "review_clips")
        )
    ):
        console.print("[red]MISMATCH[/red] manifest and database job metadata differ")
        mismatch = True
    if len(db_rows) != total:
        console.print("[red]MISMATCH[/red] database does not contain every planned clip")
        mismatch = True

    table = Table(title="Verify results")
    table.add_column("clip")
    table.add_column("match")
    table.add_column("details")
    indices = sorted(db_rows.keys() | manifest_rows.keys() | files.keys())
    for position, index in enumerate(indices, 1):
        if json_progress:
            typer.echo(
                json.dumps(
                    {
                        "event": "verify_clip",
                        "index": index,
                        "position": position - 1,
                        "total": len(indices),
                    }
                )
            )
        db_row = db_rows.get(index)
        manifest_row = manifest_rows.get(index)
        reasons: list[str] = []
        if index < 1 or index > total:
            reasons.append("clip index is outside the job plan")
        if db_row is None or manifest_row is None:
            reasons.append("missing database or manifest clip record")
        elif db_row["state"] != manifest_row.get("state"):
            reasons.append("database and manifest clip states differ")
        else:
            for key in ("start_us", "duration_us"):
                if key in manifest_row and manifest_row[key] != db_row[key]:
                    reasons.append(f"recorded {key} differs")
            if db_row["state"] in _PUBLISHED:
                reasons.extend(clip_issues(out_dir, db_row, manifest_row, deep=deep, total=total))
                stored_path = manifest_row.get("path") or db_row.get("output_path")
                expected = (
                    Path(stored_path).name
                    if isinstance(stored_path, str)
                    else f"clip_{index:0{width}d}.webm"
                )
                reasons.extend(
                    f"unexpected published file: {name}"
                    for name in files.get(index, ())
                    if name != expected
                )
            elif index in files:
                reasons.append(f"unexpected published file with state {db_row['state']}")
        mismatch |= bool(reasons)
        if json_progress:
            typer.echo(
                json.dumps(
                    {
                        "event": "verify_result",
                        "index": index,
                        "position": position,
                        "total": len(indices),
                        "issues": reasons,
                    }
                )
            )
        else:
            table.add_row(
                f"{index:0{width}d}",
                "[red]MISMATCH" if reasons else "[green]OK",
                "; ".join(reasons),
            )
    if not json_progress:
        console.print(table)
    return mismatch


def _rebuild_from_manifest(
    console: Console,
    db_path: Path,
    input_path: Path,
    manifest: dict[str, object],
    out_dir: Path,
    *,
    deep: bool = False,
) -> None:
    """Repair a healthy database in place, or install a fully rebuilt database."""
    records = manifest_clips(manifest)
    if not records:
        raise ValueError("manifest contains no clip records")
    if db_path.is_symlink():
        raise ValueError("database path is a symbolic link")
    recorded_input = manifest.get("input_path")
    if recorded_input is not None and (
        not isinstance(recorded_input, str) or Path(recorded_input).resolve() != input_path
    ):
        raise ValueError("manifest belongs to a different input")

    damaged = db_path.exists()
    if damaged:
        try:
            conn = _connect(db_path)
            try:
                check = conn.execute("PRAGMA quick_check").fetchone()
                if check != ("ok",):
                    raise sqlite3.DatabaseError("SQLite integrity check failed")
                repaired = _repair_rows(conn, db_path, input_path, out_dir, manifest, records, deep)
            finally:
                conn.close()
        except sqlite3.DatabaseError as exc:
            if (
                getattr(exc, "sqlite_errorcode", None)
                not in (
                    sqlite3.SQLITE_CORRUPT,
                    sqlite3.SQLITE_NOTADB,
                )
                and str(exc) != "SQLite integrity check failed"
            ):
                raise
        else:
            atomic_write_json(out_dir / "manifest.json", repaired)
            console.print(f"[green]Rebuilt:[/green] {len(records)} clip records reconciled.")
            return

    if recorded_input is None:
        raise ValueError("legacy manifest does not identify its input without a database")
    ensure_private_dir(db_path.parent)
    with tempfile.TemporaryDirectory(prefix=".clipforge-rebuild-", dir=db_path.parent) as work:
        replacement = Path(work) / db_path.name
        conn = _connect(replacement)
        try:
            repaired = _repair_rows(conn, replacement, input_path, out_dir, manifest, records, deep)
        finally:
            conn.close()
        if damaged:
            sidecars = [db_path.with_name(f"{db_path.name}{suffix}") for suffix in ("-wal", "-shm")]
            if any(p.exists() for p in sidecars):
                raise ValueError(
                    "corrupt database has WAL files; preserve it and its WAL files "
                    "elsewhere before rebuilding"
                )
            backup_dir = Path(tempfile.mkdtemp(prefix="clipforge-corrupt-", dir=db_path.parent))
            shutil.copy2(db_path, backup_dir / db_path.name)
            console.print(f"Saved the damaged database in {backup_dir}")
            atomic_publish(replacement, db_path)
        else:
            os.link(replacement, db_path)
    atomic_write_json(out_dir / "manifest.json", repaired)
    console.print(f"[green]Rebuilt:[/green] {len(records)} clip records reconciled.")


def _repair_rows(
    conn: sqlite3.Connection,
    db_path: Path,
    input_path: Path,
    out_dir: Path,
    manifest: dict[str, object],
    records: dict[int, dict[str, object]],
    deep: bool,
) -> dict[str, object]:
    init_schema(conn)
    found = job_exists(db_path, input_path, out_dir)
    if not found and (jobs_at_output(db_path, out_dir) or manifest.get("input_path") is None):
        raise ValueError("cannot establish that this manifest owns the output directory")
    existing = load_job(db_path, found[0]) if found else None
    old_clips = (
        {cast(int, row["index"]): row for row in load_job_clips(db_path, found[0])} if found else {}
    )
    if found and manifest.get("job_id") != found[0]:
        raise ValueError("manifest job id does not match the existing job")
    total = manifest.get("total_clips", existing["total_clips"] if existing else max(records))
    if type(total) is not int or total < max(records.keys() | old_clips.keys()):
        raise ValueError("manifest has an invalid planned clip count")
    snapshot = existing["config_snapshot"] if existing else manifest.get("config_snapshot")
    if not isinstance(snapshot, dict):
        snapshot = {"input_fingerprint": fingerprint(input_path)}
    if not source_matches(input_path, snapshot.get("input_fingerprint")):
        raise ValueError("cannot rebuild against a changed source")

    rebuilt_records: list[dict[str, object]] = []
    with transaction(conn):
        if found:
            job_id = found[0]
        else:
            wanted = manifest.get("job_id")
            if type(wanted) is not int or not 0 < wanted < 2**63:
                raise ValueError("manifest has an invalid job id")
            if conn.execute("SELECT 1 FROM jobs WHERE id = ?", (wanted,)).fetchone():
                wanted = None
            cursor = conn.execute(
                "INSERT INTO jobs (id,input_path,output_dir,state,config_snapshot,created_at,"
                "updated_at) VALUES (?,?,?,?,?,?,?)",
                (
                    wanted,
                    str(input_path),
                    str(out_dir),
                    JobState.INTERRUPTED.value,
                    json.dumps(snapshot),
                    time.time(),
                    time.time(),
                ),
            )
            assert cursor.lastrowid is not None
            job_id = cursor.lastrowid

        known_rows = old_clips | records
        for index, record in sorted(known_rows.items()):
            previous = old_clips.get(index, {})
            start = record.get("start_us", previous.get("start_us"))
            duration = record.get("duration_us", previous.get("duration_us"))
            if type(start) is not int or start < 0 or type(duration) is not int or duration <= 0:
                raise ValueError(f"missing or invalid timing for clip {index}")
            if previous and (start, duration) != (previous["start_us"], previous["duration_us"]):
                raise ValueError(
                    f"manifest timing differs from the recorded timing for clip {index}"
                )
            state = ClipState(cast(str, record.get("state")))
            path = None
            size = 0
            error = record.get("error", previous.get("error_message"))
            if state.value in _PUBLISHED:
                stored_path = (
                    record.get("path") or record.get("output_path") or previous.get("output_path")
                )
                issues = clip_issues(
                    out_dir,
                    previous if previous.get("state") in _PUBLISHED else {"index": index},
                    {**record, "path": stored_path},
                    deep=deep or not (previous.get("sha256") or record.get("sha256")),
                    total=total,
                )
                if issues:
                    state, error = ClipState.FAILED, "; ".join(issues)
                else:
                    name = (
                        Path(stored_path).name
                        if isinstance(stored_path, str)
                        else (f"clip_{index:0{max(4, len(str(total)))}d}.webm")
                    )
                    path = str(out_dir / name)
                    size = Path(path).stat().st_size
            elif state in (ClipState.ENCODING, ClipState.VERIFYING, ClipState.RETRYING):
                state = ClipState.PENDING

            digest = (record.get("sha256") or sha256_file(Path(path))) if path else None
            quality_score = record.get("quality_score", previous.get("quality_score"))
            if quality_score == float("inf"):
                quality_score = "inf"
            rebuilt_records.append(
                {
                    **previous,
                    **record,
                    "index": index,
                    "start_us": start,
                    "duration_us": duration,
                    "state": state.value,
                    "path": path,
                    "size_bytes": size,
                    "error": error,
                    "quality_score": quality_score,
                    "sha256": digest,
                }
            )
            conn.execute(
                """INSERT INTO clips (
                job_id, "index", start_us, duration_us, state, output_path, size_bytes,
                error_message,
                size_attempts, fault_retries, total_encodes, two_pass, crf, degradation,
                quality_metric, quality_score, quality_threshold, sha256
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT (job_id, "index") DO UPDATE SET
                    start_us=excluded.start_us, duration_us=excluded.duration_us,
                    state=excluded.state,
                    output_path=excluded.output_path, size_bytes=excluded.size_bytes,
                    error_message=excluded.error_message, size_attempts=excluded.size_attempts,
                    fault_retries=excluded.fault_retries, total_encodes=excluded.total_encodes,
                    two_pass=excluded.two_pass, crf=excluded.crf, degradation=excluded.degradation,
                    quality_metric=excluded.quality_metric, quality_score=excluded.quality_score,
                    quality_threshold=excluded.quality_threshold, sha256=excluded.sha256
                """,
                (
                    job_id,
                    index,
                    start,
                    duration,
                    state.value,
                    path,
                    size,
                    error,
                    record.get("size_attempts", previous.get("size_attempts", 0)),
                    record.get("fault_retries", previous.get("fault_retries", 0)),
                    record.get("total_encodes", previous.get("total_encodes", 0)),
                    record.get("two_pass", previous.get("two_pass", False)),
                    record.get("crf", previous.get("crf", 32)),
                    json.dumps(record.get("degradation", previous.get("degradation", []))),
                    record.get("quality_metric", previous.get("quality_metric")),
                    float("inf") if quality_score == "inf" else quality_score,
                    record.get("quality_threshold", previous.get("quality_threshold")),
                    digest,
                ),
            )

        counts = dict(
            conn.execute(
                "SELECT state, count(*) FROM clips WHERE job_id = ? GROUP BY state", (job_id,)
            )
        )
        completed = counts.get(ClipState.COMPLETED.value, 0)
        failed = sum(counts.get(state, 0) for state in _FAILED)
        review = counts.get(ClipState.NEEDS_REVIEW.value, 0)
        if completed + failed + review < total:
            final_state = JobState.INTERRUPTED
        elif failed or review:
            final_state = JobState.COMPLETED_WITH_ISSUES if completed or review else JobState.FAILED
        else:
            final_state = JobState.COMPLETED
        source_state = existing["state"] if existing else manifest.get("state")
        if source_state == JobState.PAUSED.value and final_state == JobState.INTERRUPTED:
            final_state = JobState.PAUSED
        if source_state == JobState.CANCELLED.value:
            final_state = JobState.CANCELLED
        conn.execute(
            "UPDATE jobs SET state=?, total_clips=?, completed_clips=?, failed_clips=?, "
            "review_clips=?, updated_at=? WHERE id=?",
            (final_state.value, total, completed, failed, review, time.time(), job_id),
        )
    return {
        "schema_version": METADATA_VERSION,
        "job_id": job_id,
        "input_path": str(input_path),
        "config_snapshot": snapshot,
        "state": final_state.value,
        "clip_count": len(rebuilt_records),
        "total_clips": total,
        "completed_clips": completed,
        "failed_clips": failed,
        "review_clips": review,
        "clips": rebuilt_records,
    }
