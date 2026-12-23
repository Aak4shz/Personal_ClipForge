"""Resume and crash-recovery logic (Phase 9, FR-RES-01 to FR-RES-07, RULE-22).

Turns the Phase 8 memory (SQLite job row, per-clip state, manifest) into
behavior: an interrupted job resumes exactly where it stopped, without
re-encoding finished clips or losing any that were in flight.
"""

from __future__ import annotations

import re
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast

from clipforge.core.config import ClipForgeConfig, default_config_path, load_config
from clipforge.core.constants import MAX_CLIP_SIZE_BYTES, ClipState, JobState
from clipforge.core.errors import UsageError
from clipforge.manager.locks import JobLock
from clipforge.planner.plan import JobPlan, plan_job
from clipforge.probe.metadata import ProbeData
from clipforge.storage.db import connect
from clipforge.storage.repo import (
    job_exists,
    load_job_clips,
    reset_in_flight_clips,
    set_job_state,
)
from clipforge.utils.atomic import atomic_publish
from clipforge.utils.hashing import sha256_file

_CONFIG_SECTIONS = (
    "processing",
    "output",
    "optimizer",
    "quality",
    "fault_tolerance",
    "performance",
)
PUBLISHED_STATES = (ClipState.COMPLETED.value, ClipState.NEEDS_REVIEW.value)


def _published_path(output_dir: Path, clip: dict[str, object]) -> Path | None:
    path = clip["output_path"]
    if isinstance(path, str):
        name = Path(path).name
        match = re.fullmatch(r"clip_([0-9]{1,20})\.webm", name)
        if match and int(match[1]) == clip["index"]:
            return output_dir / name
    return None


def has_verified_file(path: Path | None, clip: dict[str, object]) -> bool:
    digest = clip.get("sha256")
    return (
        path is not None
        and isinstance(digest, str)
        and bool(digest)
        and not path.is_symlink()
        and path.is_file()
        and 0 < path.stat().st_size <= MAX_CLIP_SIZE_BYTES
        and path.stat().st_size == clip["size_bytes"]
        and sha256_file(path) == digest
    )


def unverified_published_clips(
    output_dir: Path, clips: list[dict[str, object]]
) -> list[dict[str, object]]:
    """Locate published records that cannot be matched to their stored digest."""
    invalid = []
    for clip in clips:
        if clip["state"] not in PUBLISHED_STATES:
            continue
        try:
            if not has_verified_file(_published_path(output_dir, clip), clip):
                invalid.append(clip)
        except OSError as exc:
            raise UsageError(
                what=f"cannot check published clip {clip['index']} in {output_dir}",
                meaning=str(exc),
            ) from exc
    return invalid


def fingerprint_file(path: Path) -> str:
    """SHA-256 hex digest of the whole file, used for duplicate detection.

    Reads in bounded chunks so multi-gigabyte inputs never load into memory.
    """
    return sha256_file(path)


def config_from_snapshot(
    snapshot: object,
    overrides: Mapping[str, Any] | None = None,
) -> ClipForgeConfig:
    """Restore a job's ClipForgeConfig from its stored config_snapshot (RULE-27)."""
    cfg_file = default_config_path()
    base_cfg = load_config(config_file=cfg_file if cfg_file.is_file() else None)
    data = base_cfg.model_dump()
    if isinstance(snapshot, Mapping):
        for section in _CONFIG_SECTIONS:
            sec_val = snapshot.get(section)
            if isinstance(sec_val, Mapping) and isinstance(data.get(section), dict):
                merged = dict(data[section])
                merged.update(sec_val)
                data[section] = merged
    merged_cfg = ClipForgeConfig.model_validate(data)
    if not overrides:
        return merged_cfg
    # Apply explicit CLI overrides on top of the snapshot (e.g. retry --profile).
    flat = merged_cfg.model_dump()
    for dotted_key, val in overrides.items():
        head, sep, rest = dotted_key.partition(".")
        if not sep:
            flat[head] = val
        elif isinstance(flat.get(head), dict):
            flat[head][rest] = val
    return ClipForgeConfig.model_validate(flat)


def plan_from_snapshot(
    probe: ProbeData,
    snapshot: object,
    config: ClipForgeConfig,
) -> JobPlan:
    """Rebuild the JobPlan using the job's stored config and range snapshot."""
    start_us = 0
    end_us: int | None = None
    if isinstance(snapshot, Mapping):
        rng = snapshot.get("range")
        if isinstance(rng, Mapping):
            raw_start = rng.get("start_us")
            raw_end = rng.get("end_us")
            if isinstance(raw_start, int):
                start_us = raw_start
            if isinstance(raw_end, int):
                end_us = raw_end
    return plan_job(
        probe=probe,
        clip_duration_seconds=config.processing.clip_duration_seconds,
        tail_policy=config.processing.tail_policy,
        min_tail_seconds=config.processing.min_tail_seconds,
        audio_channels_policy=config.output.audio_channels,
        target_bytes=config.output.target_size_bytes,
        source_start_us=start_us,
        source_end_us=end_us,
    )


def validate_saved_boundaries(
    plan: JobPlan, clips: list[dict[str, object]], *, total: object = None
) -> None:
    """Refuse recovery if the new plan changes saved clip timing or count."""
    if type(total) is int and total > 0 and total != plan.clip_count:
        raise UsageError(
            what=f"saved clip count {total} differs from the recovery plan ({plan.clip_count})",
            fix="keep this output folder and start a new split in a separate folder",
        )
    for clip in clips:
        index = cast(int, clip["index"])
        if 1 <= index <= plan.clip_count:
            boundary = plan.boundaries[index - 1]
            if (clip["start_us"], clip["duration_us"]) == (boundary.start_us, boundary.duration_us):
                continue
        raise UsageError(
            what=f"saved timing differs from the recovery plan for clip {index}",
            meaning="the recovered job would assign a different time range to this clip",
            fix="keep this output folder and start a new split in a separate folder",
        )


def recover_publications(output_dir: Path, clips: list[dict[str, object]]) -> None:
    """Finish publishing a verified clip whose terminal state already committed."""
    tmp_dir = output_dir / ".clipforge_tmp"
    if tmp_dir.is_symlink():
        raise UsageError(
            what=f"linked work directory: {tmp_dir}",
            meaning="the work directory must stay inside the output folder",
            fix="restore the original work directory before resuming",
        )
    for clip in clips:
        if clip["state"] not in PUBLISHED_STATES:
            continue
        final = _published_path(output_dir, clip)
        if final is None:
            continue
        staged = tmp_dir / f"{final.name}.ready"
        if staged.is_symlink():
            raise UsageError(
                what=f"linked staged file: {staged}",
                meaning="a verified clip cannot be published from a symbolic link",
                fix="restore the original work directory before resuming",
            )
        if staged.is_file():
            if not has_verified_file(staged, clip):
                raise UsageError(
                    what=f"staged clip integrity check failed: {staged}",
                    fix="restore the verified staged clip before resuming",
                )
            if has_verified_file(final, clip):
                staged.unlink()
                continue
            try:
                atomic_publish(staged, final, replace=False)
            except FileExistsError as exc:
                raise UsageError(
                    what=f"cannot recover clip onto an existing file: {final}",
                    fix="move the conflicting file to a safe location before resuming",
                ) from exc


def prepare_resume(
    db_path: Path, input_path: Path, output_dir: Path
) -> tuple[int, list[dict[str, object]]]:
    with JobLock(output_dir, reentrant=True):
        return _prepare_resume_locked(db_path, input_path, output_dir.resolve())


def _prepare_resume_locked(
    db_path: Path, input_path: Path, output_dir: Path
) -> tuple[int, list[dict[str, object]]]:
    """Prepare an interrupted job for resume.

    Loads the existing job row, resets any in-flight clips back to PENDING,
    and marks published clips without a matching stored digest as PENDING
    again so they get re-encoded (RULE-66).

    Returns the job id and the list of clip dicts to process (those still
    PENDING after reset), in index order.
    """
    found = job_exists(db_path, input_path, output_dir)
    if found is None:
        raise FileNotFoundError(f"no job for {input_path} -> {output_dir}")
    job_id, state = found
    clips = load_job_clips(db_path, job_id)
    recover_publications(output_dir, clips)
    invalid = unverified_published_clips(output_dir, clips)

    # Re-open the job as PROCESSING so a second run can continue
    if not set_job_state(db_path, job_id, JobState.PROCESSING, expected=state):
        raise UsageError(what=f"job {job_id} changed state before resume")

    # Reset clips left in-flight by a crash (ENCODING / VERIFYING / RETRYING)
    reset_in_flight_clips(db_path, job_id)

    quarantine: Path | None = None
    for clip in invalid:
        path = _published_path(output_dir, clip)
        if path is not None and (path.is_symlink() or path.is_file()):
            try:
                if quarantine is None:
                    quarantine = Path(
                        tempfile.mkdtemp(prefix=".clipforge-quarantine-", dir=output_dir)
                    )
                path.rename(quarantine / path.name)
            except OSError as exc:
                raise UsageError(what=f"cannot quarantine {path}", meaning=str(exc)) from exc
        with connect(db_path) as conn:
            conn.execute(
                "UPDATE clips SET state = ?, output_path = NULL, size_bytes = 0, sha256 = NULL "
                'WHERE job_id = ? AND "index" = ?',
                (ClipState.PENDING.value, job_id, clip["index"]),
            )

    # Clips still PENDING need encoding; FAILED clips stay out (Phase 11 retry)
    clips = load_job_clips(db_path, job_id)
    pending = [c for c in clips if c["state"] == ClipState.PENDING.value]
    pending.sort(key=lambda c: cast(int, c["index"]))
    return job_id, pending
