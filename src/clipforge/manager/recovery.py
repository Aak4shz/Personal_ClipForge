"""Resume and crash-recovery logic (Phase 9, FR-RES-01 to FR-RES-07, RULE-22).

Turns the Phase 8 memory (SQLite job row, per-clip state, manifest) into
behavior: an interrupted job resumes exactly where it stopped, without
re-encoding finished clips or losing any that were in flight.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast

from clipforge.core.config import ClipForgeConfig, default_config_path, load_config
from clipforge.core.constants import TARGET_CLIP_SIZE_BYTES, ClipState, JobState
from clipforge.planner.plan import JobPlan, plan_job
from clipforge.probe.metadata import ProbeData
from clipforge.storage.db import connect
from clipforge.storage.repo import (
    job_exists,
    load_job_clips,
    reset_in_flight_clips,
    set_job_state,
)
from clipforge.utils.hashing import sha256_file

_CONFIG_SECTIONS = (
    "processing",
    "output",
    "optimizer",
    "quality",
    "fault_tolerance",
    "performance",
)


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
        target_bytes=TARGET_CLIP_SIZE_BYTES,
        source_start_us=start_us,
        source_end_us=end_us,
    )


def prepare_resume(
    db_path: Path, input_path: Path, output_dir: Path
) -> tuple[int, list[dict[str, object]]]:
    """Prepare an interrupted job for resume.

    Loads the existing job row, resets any in-flight clips back to PENDING,
    and marks clips whose output file vanished as PENDING again (so they get
    re-encoded). Completed clips with intact files are left untouched
    (RULE-66).

    Returns the job id and the list of clip dicts to process (those still
    PENDING after reset), in index order.
    """
    found = job_exists(db_path, input_path, output_dir)
    if found is None:
        raise FileNotFoundError(f"no job for {input_path} -> {output_dir}")
    job_id, _state = found

    # Re-open the job as PROCESSING so a second run can continue
    set_job_state(db_path, job_id, JobState.PROCESSING)

    # Reset clips left in-flight by a crash (ENCODING / VERIFYING / RETRYING)
    reset_in_flight_clips(db_path, job_id)

    # Reload clips after reset
    clips = load_job_clips(db_path, job_id)

    # Any COMPLETED clip whose output file disappeared goes back to PENDING
    for c in clips:
        if c["state"] == ClipState.COMPLETED.value and c["output_path"]:
            p = Path(cast(str, c["output_path"]))
            if not (p.is_file() and p.stat().st_size == c["size_bytes"]):
                with connect(db_path) as conn:
                    conn.execute(
                        'UPDATE clips SET state = ? WHERE job_id = ? AND "index" = ?',
                        (ClipState.PENDING.value, job_id, c["index"]),
                    )
                c["state"] = ClipState.PENDING.value

    # Clips still PENDING need encoding; FAILED clips stay out (Phase 11 retry)
    pending = [c for c in clips if c["state"] == ClipState.PENDING.value]
    pending.sort(key=lambda c: cast(int, c["index"]))
    return job_id, pending
