"""Structured report generation and atomic report.json writer (FR-LOG-04)."""

from __future__ import annotations

import shlex
from collections.abc import Sequence
from pathlib import Path
from typing import Any, cast

from clipforge.core.constants import ClipState, JobState
from clipforge.storage.job_metadata import METADATA_VERSION, ReportDocument, read_job_metadata
from clipforge.utils.atomic import atomic_write_json


def _recovery_command(
    input_path: Path,
    output_dir: Path,
    state: JobState,
    failed_clips: int,
    review_clips: int,
) -> str | None:
    """Return the exact CLI command to recover any incomplete/failed/review clips."""
    source, output = str(input_path.resolve()), str(output_dir.resolve())
    if not source.isprintable() or not output.isprintable():
        return None
    args = ["--output", output]
    if state in (JobState.INTERRUPTED, JobState.PAUSED):
        return shlex.join(["clipforge", "resume", *args, "--", source])
    if failed_clips > 0 or state == JobState.FAILED:
        args += ["--failed"]
    elif review_clips > 0:
        args += ["--needs-review", "--profile", "best"]
    else:
        return None
    return shlex.join(["clipforge", "retry", *args, "--", source])


def build_job_report(
    *,
    job_id: int,
    input_path: Path,
    output_dir: Path,
    state: JobState,
    total_clips: int,
    completed_clips: int,
    failed_clips: int,
    review_clips: int,
    elapsed_seconds: float,
    clips: Sequence[dict[str, object]],
) -> dict[str, Any]:
    """Build the canonical FR-LOG-04 report dictionary from clip records."""
    total_encodes = 0
    degraded_clips = 0
    largest_clip: dict[str, object] | None = None
    failures: list[dict[str, object]] = []
    portable_clips: list[dict[str, object]] = []

    for c in clips:
        if c.get("quality_score") == float("inf"):
            c = {**c, "quality_score": "inf"}
        portable_clips.append(c)
        encodes = int(cast(int, c.get("total_encodes") or 0))
        total_encodes += encodes
        deg = c.get("degradation")
        if isinstance(deg, (list, tuple)) and len(deg) > 0:
            degraded_clips += 1
        size_bytes = int(cast(int, c.get("size_bytes") or 0))
        c_state = str(c.get("state") or "")
        if c_state == ClipState.COMPLETED.value and (
            largest_clip is None or size_bytes > cast(int, largest_clip["size_bytes"])
        ):
            largest_clip = {
                "index": c.get("index"),
                "path": c.get("path") or c.get("output_path"),
                "size_bytes": size_bytes,
            }
        if c_state in {
            ClipState.FAILED.value,
            ClipState.FAILED_SIZE.value,
            ClipState.FAILED_LIMIT.value,
            ClipState.NEEDS_REVIEW.value,
        }:
            failures.append(
                {
                    "index": c.get("index"),
                    "state": c_state,
                    "error": c.get("error") or c.get("error_message"),
                    "quality_metric": c.get("quality_metric"),
                    "quality_score": c.get("quality_score"),
                }
            )

    return {
        "schema_version": METADATA_VERSION,
        "job_id": job_id,
        "input_path": str(input_path),
        "output_dir": str(output_dir),
        "state": state.value,
        "expected_clips": total_clips,
        "completed_clips": completed_clips,
        "review_clips": review_clips,
        "failed_clips": failed_clips,
        "total_encodes": total_encodes,
        "degraded_clips": degraded_clips,
        "largest_clip": largest_clip,
        "total_time_seconds": round(max(0.0, elapsed_seconds), 3),
        "failures": failures,
        "recovery_command": _recovery_command(
            input_path, output_dir, state, failed_clips, review_clips
        ),
        "clips": portable_clips,
    }


def write_report(output_dir: Path, report: dict[str, Any]) -> Path:
    """Atomically write report.json into output_dir."""
    output_dir.mkdir(parents=True, exist_ok=True)
    report_path = output_dir / "report.json"
    atomic_write_json(report_path, report)
    return report_path


def read_report(output_dir: Path) -> dict[str, Any] | None:
    """Read and validate report.json, or return None when it is absent."""
    return read_job_metadata(output_dir / "report.json", ReportDocument)


def redact_report(report: dict[str, Any]) -> dict[str, Any]:
    """Keep only known status and numeric fields for sharing."""
    redacted = {
        key: report[key]
        for key in (
            "job_id",
            "state",
            "expected_clips",
            "completed_clips",
            "review_clips",
            "failed_clips",
            "total_encodes",
            "degraded_clips",
            "total_time_seconds",
        )
    }
    largest = report.get("largest_clip")
    return {
        **redacted,
        "schema_version": METADATA_VERSION,
        "input_path": "[redacted]",
        "output_dir": "[redacted]",
        "largest_clip": {"index": largest["index"], "size_bytes": largest["size_bytes"]}
        if largest
        else None,
        "failures": [{"index": row["index"], "state": row["state"]} for row in report["failures"]],
        "clips": [
            {
                key: row[key]
                for key in ("index", "state", "size_bytes", "total_encodes")
                if key in row
            }
            for row in report["clips"]
        ],
        "recovery_command": None,
    }
