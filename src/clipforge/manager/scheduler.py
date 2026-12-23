"""Database-backed job scheduler and execution loop.

Phase 5 / Phase 8 / Phase 9; FR-ENC-05, FR-ENC-07, FR-RES-04, RULE-22, RULE-30.

Every clip state change commits to SQLite before the corresponding filesystem
mutation happens (the transaction rule).
"""

from __future__ import annotations

import contextlib
import tempfile
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from clipforge.core.config import ClipForgeConfig
from clipforge.core.constants import (
    MAX_FAULT_RETRIES,
    ClipState,
    ExitCode,
    JobState,
)
from clipforge.core.errors import FatalJobError, UsageError
from clipforge.encoding.builder import build_clip_command
from clipforge.encoding.profiles import calculate_lag_in_frames
from clipforge.encoding.progress import ProgressFrame
from clipforge.encoding.runner import detect_vaapi_device, run_encode
from clipforge.encoding.verify import verify_clip
from clipforge.manager.classifier import FaultClass, classify
from clipforge.manager.locks import JobLock
from clipforge.manager.recovery import (
    has_verified_file,
    recover_publications,
    validate_saved_boundaries,
)
from clipforge.monitoring.counters import assert_counter_invariant
from clipforge.monitoring.logs import bound_stderr_tail, configure_job_logger
from clipforge.monitoring.sampler import (
    DiskFullError,
    apply_ram_guard,
    assert_disk_fit,
    free_bytes,
    wait_for_thermal_cooldown,
)
from clipforge.optimizer.budget import (
    budget_audio_bitrate_bps,
    calculate_budget,
)
from clipforge.optimizer.ladder import (
    DegradationState,
    next_degradation_step,
)
from clipforge.optimizer.quality import (
    QualityVerdict,
    check_quality_gate,
    require_quality_support,
)
from clipforge.optimizer.size_loop import (
    adjust_crf_for_underuse,
    can_retry_size,
    check_underuse,
    is_oversize,
    recalculate_bitrate,
    should_promote_two_pass,
)
from clipforge.planner.plan import JobPlan
from clipforge.probe.metadata import ProbeData
from clipforge.reporting.report import build_job_report, write_report
from clipforge.storage.db import _connect
from clipforge.storage.job_metadata import MetadataError
from clipforge.storage.manifest import manifest_clips, read_manifest, write_manifest
from clipforge.storage.repo import (
    append_attempt,
    create_job,
    insert_clip,
    jobs_at_output,
    load_job,
    load_job_clips,
    log_event,
    set_job_counts,
    set_job_state,
    update_clip_state,
)
from clipforge.storage.schema import init_schema
from clipforge.utils.atomic import atomic_publish
from clipforge.utils.hashing import fingerprint, sha256_file, source_version
from clipforge.utils.paths import validate_output_dir


def _clean_passlogs(tmp_dir: Path, clip_filename: str) -> None:
    """Remove any temporary two-pass analysis log files."""
    for p in tmp_dir.glob(f"{clip_filename}_passlog*"):
        with contextlib.suppress(OSError):
            p.unlink(missing_ok=True)


@dataclass(frozen=True)
class ClipResult:
    """Outcome of processing an individual clip."""

    index: int
    start_us: int
    duration_us: int
    state: ClipState
    output_path: Path | None
    size_bytes: int
    size_attempts: int
    fault_retries: int
    total_encodes: int
    two_pass: bool = False
    crf: int = 32
    error_message: str | None = None
    degradation: tuple[str, ...] = ()
    quality_metric: str | None = None
    quality_score: float | None = None
    quality_threshold: float | None = None


@dataclass(frozen=True)
class JobResult:
    """Outcome of processing the complete job."""

    input_path: Path
    output_dir: Path
    state: JobState
    clip_results: list[ClipResult]
    total_clips: int
    completed_clips: int
    failed_clips: int
    review_clips: int


def _terminal_clip_states() -> frozenset[str]:
    """Clip states that are terminal and should be skipped on resume (RULE-66)."""
    return frozenset(
        {
            ClipState.COMPLETED.value,
            ClipState.NEEDS_REVIEW.value,
            ClipState.FAILED.value,
            ClipState.FAILED_SIZE.value,
            ClipState.FAILED_LIMIT.value,
        }
    )


def run_job(
    plan: JobPlan,
    probe: ProbeData,
    config: ClipForgeConfig,
    output_dir: Path,
    db_path: Path | None = None,
    job_id: int | None = None,
    on_clip_start: Callable[[int, int], None] | None = None,
    on_clip_progress: Callable[[int, ProgressFrame], None] | None = None,
    on_clip_done: Callable[[ClipResult], None] | None = None,
    on_clip_phase: Callable[[int, str, int], None] | None = None,
    on_job_started: Callable[[int], None] | None = None,
) -> JobResult:
    """Execute the full job sequentially with SQLite persistence (RULE-22).

    Every clip state change commits to SQLite before the corresponding
    filesystem mutation. A job killed at any moment leaves a database that
    opens consistently and describes exactly what finished.

    When ``job_id`` is given, the job is resumed: clips already in a terminal
    state are skipped without re-encoding (RULE-66).

    Args:
        plan: Prepared job boundaries and feasibility plan.
        probe: Source media probe data.
        config: Effective configuration for encoding, limits, and retries.
        output_dir: Directory where final clips and temporary parts will live.
        db_path: SQLite database path. Defaults to ``config.paths.database``.
        job_id: Existing job id to resume, or None to create a new job.
        on_clip_start: Optional callback when a clip starts (idx_1_based, total).
        on_clip_progress: Optional callback invoked on FFmpeg progress frames.
        on_clip_done: Optional callback invoked when a clip finishes.
        on_clip_phase: Optional callback providing clip phase and encode attempt.
        on_job_started: Optional callback providing the persisted job ID.

    Returns:
        JobResult summarizing the outcome of all clips.
    """
    require_quality_support(config.quality.metric)
    validate_output_dir(plan.input_path, output_dir)
    output_dir = output_dir.resolve()
    tmp_dir = output_dir / ".clipforge_tmp"

    with JobLock(output_dir, reentrant=True):
        if tmp_dir.is_symlink() or (tmp_dir.exists() and not tmp_dir.is_dir()):
            raise UsageError(
                what=f"invalid work directory: {tmp_dir}",
                meaning="the internal work directory must be a real directory",
                fix="choose a different output folder",
            )
        return _run_job_locked(
            plan=plan,
            probe=probe,
            config=config,
            output_dir=output_dir,
            db_path=db_path,
            job_id=job_id,
            on_clip_start=on_clip_start,
            on_clip_progress=on_clip_progress,
            on_clip_done=on_clip_done,
            on_clip_phase=on_clip_phase,
            on_job_started=on_job_started,
            tmp_dir=tmp_dir,
        )


def _run_job_locked(
    plan: JobPlan,
    probe: ProbeData,
    config: ClipForgeConfig,
    output_dir: Path,
    db_path: Path | None,
    job_id: int | None,
    on_clip_start: Callable[[int, int], None] | None,
    on_clip_progress: Callable[[int, ProgressFrame], None] | None,
    on_clip_done: Callable[[ClipResult], None] | None,
    on_clip_phase: Callable[[int, str, int], None] | None,
    on_job_started: Callable[[int], None] | None,
    tmp_dir: Path,
) -> JobResult:
    """Job body executed while holding the output-folder lock (Phase 9)."""

    if db_path is None:
        db_path = config.paths.database

    job_started_at = time.monotonic()
    source_file = plan.input_path.resolve()
    checked_source = source_version(source_file)
    processing_snapshot = config.processing.model_dump()
    processing_snapshot["clip_duration_seconds"] = plan.clip_duration_us / 1_000_000.0
    config_snapshot = {
        "processing": processing_snapshot,
        "output": config.output.model_dump(),
        "optimizer": config.optimizer.model_dump(),
        "quality": config.quality.model_dump(),
        "fault_tolerance": config.fault_tolerance.model_dump(),
        "performance": config.performance.model_dump(),
        "range": {
            "start_us": plan.source_start_us,
            "end_us": plan.source_start_us + plan.total_duration_us,
        },
    }

    # Ensure schema exists before any DB write (RULE-22)
    _schema_conn = _connect(db_path)
    try:
        init_schema(_schema_conn)
    finally:
        _schema_conn.close()

    owners = jobs_at_output(db_path, output_dir)
    if job_id is None:
        reserved = ("manifest.json", "report.json", ".clipforge_tmp")
        occupied = any(
            (output_dir / name).exists() or (output_dir / name).is_symlink() for name in reserved
        )
        if owners or occupied or any(output_dir.glob("clip_*.webm")):
            raise UsageError(
                what=f"output folder already contains a job: {output_dir}",
                meaning="ClipForge output belongs to one job",
                fix="resume the existing job or choose a different output folder",
            )
        existing: list[dict[str, object]] = []
        config_snapshot["input_fingerprint"] = fingerprint(source_file)
    else:
        if len(owners) != 1 or owners[0][:2] != (job_id, plan.input_path.resolve()):
            raise UsageError(
                what=f"job {job_id} does not exclusively own {output_dir}",
                fix="verify the output in a separate folder before continuing",
            )
        existing = load_job_clips(db_path, job_id)
        saved_job = load_job(db_path, job_id)
        validate_saved_boundaries(plan, existing, total=saved_job and saved_job["total_clips"])
        recover_publications(output_dir, existing)
        if saved_job is not None and isinstance(saved_job["config_snapshot"], dict):
            config_snapshot = saved_job["config_snapshot"]

    terminal_states = _terminal_clip_states()
    remaining = plan.clip_count - sum(c["state"] in terminal_states for c in existing)
    if remaining:
        assert_disk_fit(output_dir, remaining, config.output.max_size)
    if job_id is None:
        job_id = create_job(
            db_path, plan.input_path, output_dir, cast(dict[str, object], config_snapshot)
        )
    # Don't erase a cooperative pause requested during preparation.
    current = load_job(db_path, job_id)
    if current is not None and current["state"] != JobState.PAUSED.value:
        set_job_state(db_path, job_id, JobState.PROCESSING, expected=str(current["state"]))
    if on_job_started:
        on_job_started(job_id)
    tmp_dir.mkdir(mode=0o700, exist_ok=True)

    logger, close_logger = configure_job_logger(config.paths.logs, job_id)
    logger.info(
        "job %d started: input=%s output=%s clips=%d profile=%s",
        job_id,
        plan.input_path,
        output_dir,
        plan.clip_count,
        config.output.profile,
    )
    log_event(
        db_path,
        job_id,
        "job_started",
        f"started {plan.clip_count} clips into {output_dir}",
    )

    clip_results = [
        ClipResult(
            index=cast(int, row["index"]),
            start_us=cast(int, row["start_us"]),
            duration_us=cast(int, row["duration_us"]),
            state=ClipState(row["state"]),
            output_path=(
                output_dir / Path(cast(str, row["output_path"])).name
                if row["output_path"]
                else None
            ),
            size_bytes=cast(int, row["size_bytes"]),
            size_attempts=cast(int, row["size_attempts"]),
            fault_retries=cast(int, row["fault_retries"]),
            total_encodes=cast(int, row["total_encodes"]),
            two_pass=bool(row["two_pass"]),
            crf=cast(int, row["crf"]),
            error_message=cast(str | None, row["error_message"]),
            degradation=tuple(cast(list[str], row["degradation"])),
            quality_metric=cast(str | None, row["quality_metric"]),
            quality_score=cast(float | None, row["quality_score"]),
            quality_threshold=cast(float | None, row["quality_threshold"]),
        )
        for row in existing
        if row["state"] in terminal_states
    ]
    finished = {c.index for c in clip_results}
    existing_by_index = {row["index"]: row for row in existing}
    counts = Counter(c.state for c in clip_results)
    failure_states = (ClipState.FAILED, ClipState.FAILED_SIZE, ClipState.FAILED_LIMIT)
    padding = max(4, len(str(plan.clip_count)))
    job_state = JobState.PROCESSING
    part_path: Path | None = None
    interrupted_count = 0

    def _manifest_record(c: ClipResult, digest: object) -> dict[str, object]:
        path = c.output_path
        return {
            "index": c.index,
            "start_us": c.start_us,
            "duration_us": c.duration_us,
            "state": c.state.value,
            "size_bytes": c.size_bytes,
            "path": str(path) if path else None,
            "sha256": digest,
            "crf": c.crf,
            "two_pass": c.two_pass,
            "size_attempts": c.size_attempts,
            "fault_retries": c.fault_retries,
            "total_encodes": c.total_encodes,
            "error": c.error_message,
            "degradation": list(c.degradation),
            "quality_metric": c.quality_metric,
            "quality_score": "inf" if c.quality_score == float("inf") else c.quality_score,
            "quality_threshold": c.quality_threshold,
        }

    old_records: dict[int, dict[str, object]] = {}
    with contextlib.suppress(MetadataError, ValueError):
        old_manifest = read_manifest(output_dir)
        if old_manifest is not None and old_manifest.get("job_id") == job_id:
            old_records = manifest_clips(old_manifest)
    saved_hashes = {row["index"]: row.get("sha256") for row in existing}
    records = [
        _manifest_record(
            c,
            saved_hashes.get(c.index)
            or old_records.get(c.index, {}).get("sha256")
            or (
                sha256_file(c.output_path)
                if c.output_path and c.output_path.is_file() and not c.output_path.is_symlink()
                else None
            ),
        )
        for c in clip_results
    ]
    set_job_counts(
        db_path,
        job_id,
        plan.clip_count,
        counts[ClipState.COMPLETED],
        sum(counts[s] for s in failure_states),
        counts[ClipState.NEEDS_REVIEW],
    )

    # Hardware acceleration (FR-ENC-08): off by default; probe VAAPI only when requested.
    vaapi_device: Path | None = (
        detect_vaapi_device() if config.performance.hw_accel in ("auto", "vaapi") else None
    )
    vaapi_failed_fallback = False

    def _on_interrupt() -> None:
        nonlocal interrupted_count
        interrupted_count += 1
        if interrupted_count >= 2:
            # Second Ctrl+C: exit immediately, leave whatever is on disk.
            raise SystemExit(ExitCode.INTERRUPTED.value) from None
        raise KeyboardInterrupt

    try:
        for boundary in plan.boundaries:
            # Cooperative pause (Phase 12): a queue pause flips the job row to
            # PAUSED; the active clip finishes, the rest stay pending.
            current_job = load_job(db_path, job_id)
            if current_job is not None and current_job["state"] == JobState.PAUSED.value:
                job_state = JobState.PAUSED
                break

            clip_idx = boundary.index + 1
            if clip_idx in finished:
                continue

            if on_clip_start:
                on_clip_start(clip_idx, plan.clip_count)

            # Runtime disk guard before each encode (Phase 9 / Phase 13): pause
            # the job cleanly with completed clips intact and raise FatalJobError.
            avail_bytes = free_bytes(output_dir)
            if avail_bytes < config.output.max_size:
                set_job_state(db_path, job_id, JobState.PAUSED)
                raise DiskFullError(
                    what=(
                        f"disk full before clip {clip_idx}: "
                        f"need at least {config.output.max_size // (1024 * 1024)} MiB, "
                        f"have {avail_bytes // (1024 * 1024)} MiB"
                    ),
                    meaning="completed clips are left intact and the job has been paused",
                    fix="free space on the output volume, then open Jobs and choose Resume",
                )

            clip_filename = f"clip_{clip_idx:0{padding}d}.webm"
            part_path = tmp_dir / f"{clip_filename}.part"
            final_path = output_dir / clip_filename
            ready_path = tmp_dir / f"{clip_filename}.ready"
            part_path.unlink(missing_ok=True)
            ready_path.unlink(missing_ok=True)
            _clean_passlogs(tmp_dir, clip_filename)
            passlog_prefix = tmp_dir / f"{clip_filename}_passlog"

            # Insert clip row as PENDING (DB commit before any filesystem work).
            # On resume the row may already exist (left PENDING by recovery);
            # only insert when it is truly new.
            if clip_idx not in existing_by_index:
                insert_clip(db_path, job_id, clip_idx, boundary.start_us, boundary.duration_us)

            # Calculate initial budget and starting CRF (FR-OPT-02, 03, 05)
            audio_ch = (
                probe.primary_audio.channels
                if (probe.primary_audio and probe.primary_audio.channels is not None)
                else 0
            )
            if config.output.audio_channels == "stereo" and audio_ch > 2:
                audio_ch = 2
            audio_bps = budget_audio_bitrate_bps(
                audio_ch if probe.has_audio else 0,
                boundary.duration_us,
                config.output.target_size_bytes,
            )

            v = probe.primary_video
            source_w = v.display_width if (v and v.display_width) else (v.width if v else 1920)
            source_h = v.display_height if (v and v.display_height) else (v.height if v else 1080)
            source_fps = float(v.avg_frame_rate) if (v and v.avg_frame_rate) else 30.0
            feasibility_verdict = plan.feasibility.verdict if plan.feasibility else "comfortable"

            budget = calculate_budget(
                duration_us=boundary.duration_us,
                audio_bps=audio_bps,
                target_bytes=config.output.target_size_bytes,
                height=source_h,
                feasibility_class=feasibility_verdict,
                crf_start=config.optimizer.crf_start,
                crf_max=config.optimizer.crf_max,
            )
            current_video_bps = budget.video_bps
            current_audio_bps = budget.audio_bps
            current_crf = budget.crf
            clip_duration_sec = boundary.duration_us / 1_000_000

            degradation_state = DegradationState()
            q_verdict: QualityVerdict | None = None
            size_attempts = 0
            fault_retries = 0
            total_encodes = 0
            underuse_attempts = 0
            is_two_pass = False
            clip_state = ClipState.PENDING
            error_msg: str | None = None
            final_size = 0
            attempt_number = 0

            # Thermal-aware pause before encoding (NFR-05).
            if config.performance.thermal_pause_celsius > 0:
                wait_for_thermal_cooldown(config.performance.thermal_pause_celsius)

            while True:
                if total_encodes >= config.optimizer.max_total_encodes:
                    clip_state = ClipState.FAILED_LIMIT
                    error_msg = (
                        f"exceeded maximum total encodes ({config.optimizer.max_total_encodes})"
                    )
                    part_path.unlink(missing_ok=True)
                    _clean_passlogs(tmp_dir, clip_filename)
                    break

                timeout = max(60.0, clip_duration_sec * config.fault_tolerance.timeout_factor)

                def _progress_cb(frame: ProgressFrame, bound_idx: int = clip_idx) -> None:
                    if on_clip_progress:
                        on_clip_progress(bound_idx, frame)

                scale_dims = (
                    (degradation_state.target_width, degradation_state.target_height)
                    if (
                        degradation_state.downscaled
                        and degradation_state.target_width
                        and degradation_state.target_height
                    )
                    else None
                )
                tgt_fps = degradation_state.target_fps if degradation_state.fps_halved else None
                eff_w = scale_dims[0] if scale_dims is not None else source_w
                eff_h = scale_dims[1] if scale_dims is not None else source_h
                guard = apply_ram_guard(
                    threads=config.performance.ffmpeg_threads,
                    lag_in_frames=calculate_lag_in_frames(eff_w, eff_h),
                    max_ram_mb=config.performance.max_ram_mb,
                )
                attempt_vaapi = (
                    vaapi_device is not None and not vaapi_failed_fallback and not is_two_pass
                )

                if is_two_pass:
                    if on_clip_phase:
                        on_clip_phase(clip_idx, "analysis", attempt_number + 1)
                    # Pass 1: Analysis pass
                    pass1_cmd = build_clip_command(
                        probe=probe,
                        start_us=boundary.start_us,
                        duration_us=boundary.duration_us,
                        video_bps=current_video_bps,
                        output_part_path=part_path,
                        audio_bps=current_audio_bps,
                        profile=config.output.profile,
                        crf=current_crf,
                        threads=guard.threads,
                        audio_channels_policy=config.output.audio_channels,
                        pass_number=1,
                        passlogfile=passlog_prefix,
                        scale_dimensions=scale_dims,
                        target_fps=tgt_fps,
                        lag_in_frames=guard.lag_in_frames,
                    )
                    total_encodes += 1
                    attempt_number += 1
                    pass1_res = run_encode(
                        cmd=pass1_cmd,
                        output_part_path=part_path,
                        clip_duration_seconds=clip_duration_sec,
                        timeout=timeout,
                        max_ram_mb=config.performance.max_ram_mb,
                        on_progress=_progress_cb,
                        is_analysis_pass=True,
                    )
                    append_attempt(
                        db_path,
                        job_id,
                        clip_idx,
                        attempt_number,
                        "pass1",
                        "success" if pass1_res.success else "failed",
                        crf=current_crf,
                        duration_seconds=clip_duration_sec,
                        stderr_tail=bound_stderr_tail(pass1_res.stderr_tail),
                    )
                    logger.info(
                        "job %d clip %d attempt %d type=pass1 crf=%d result=%s",
                        job_id,
                        clip_idx,
                        attempt_number,
                        current_crf,
                        "success" if pass1_res.success else "failed",
                    )
                    if not pass1_res.success:
                        logger.error(
                            "job %d clip %d pass1 failed (exit=%s):\n%s",
                            job_id,
                            clip_idx,
                            pass1_res.exit_code,
                            pass1_res.stderr_tail,
                        )
                        _clean_passlogs(tmp_dir, clip_filename)
                        if (
                            fault_retries < config.fault_tolerance.fault_retries
                            and total_encodes < config.optimizer.max_total_encodes
                        ):
                            fault_retries += 1
                            delays = config.fault_tolerance.retry_delays_seconds
                            delay = (
                                delays[min(fault_retries - 1, len(delays) - 1)] if delays else 0.0
                            )
                            if delay > 0:
                                time.sleep(delay)
                            continue

                        clip_state = ClipState.FAILED
                        tail_err = pass1_res.stderr_tail or f"exit code {pass1_res.exit_code}"
                        error_msg = f"two-pass analysis failed: {tail_err}"
                        part_path.unlink(missing_ok=True)
                        break

                    # Check limit before pass 2
                    if total_encodes >= config.optimizer.max_total_encodes:
                        _clean_passlogs(tmp_dir, clip_filename)
                        clip_state = ClipState.FAILED_LIMIT
                        error_msg = (
                            f"exceeded maximum total encodes ({config.optimizer.max_total_encodes})"
                        )
                        part_path.unlink(missing_ok=True)
                        break

                    # Pass 2: Final encode
                    cmd = build_clip_command(
                        probe=probe,
                        start_us=boundary.start_us,
                        duration_us=boundary.duration_us,
                        video_bps=current_video_bps,
                        output_part_path=part_path,
                        audio_bps=current_audio_bps,
                        profile=config.output.profile,
                        crf=current_crf,
                        threads=guard.threads,
                        audio_channels_policy=config.output.audio_channels,
                        pass_number=2,
                        passlogfile=passlog_prefix,
                        scale_dimensions=scale_dims,
                        target_fps=tgt_fps,
                        lag_in_frames=guard.lag_in_frames,
                    )
                else:
                    cmd = build_clip_command(
                        probe=probe,
                        start_us=boundary.start_us,
                        duration_us=boundary.duration_us,
                        video_bps=current_video_bps,
                        output_part_path=part_path,
                        audio_bps=current_audio_bps,
                        profile=config.output.profile,
                        crf=current_crf,
                        threads=guard.threads,
                        audio_channels_policy=config.output.audio_channels,
                        scale_dimensions=scale_dims,
                        target_fps=tgt_fps,
                        lag_in_frames=guard.lag_in_frames,
                        use_vaapi=attempt_vaapi,
                        vaapi_device=vaapi_device,
                    )

                total_encodes += 1
                attempt_number += 1
                if on_clip_phase:
                    on_clip_phase(clip_idx, "encoding", attempt_number)
                encode_res = run_encode(
                    cmd=cmd,
                    output_part_path=part_path,
                    clip_duration_seconds=clip_duration_sec,
                    timeout=timeout,
                    max_ram_mb=config.performance.max_ram_mb,
                    on_progress=_progress_cb,
                )
                if is_two_pass:
                    _clean_passlogs(tmp_dir, clip_filename)

                append_attempt(
                    db_path,
                    job_id,
                    clip_idx,
                    attempt_number,
                    "encode",
                    "success" if encode_res.success else "failed",
                    size_bytes=encode_res.size_bytes,
                    crf=current_crf,
                    duration_seconds=clip_duration_sec,
                    stderr_tail=bound_stderr_tail(encode_res.stderr_tail),
                )
                logger.info(
                    "job %d clip %d attempt %d type=encode crf=%d bps=%d "
                    "two_pass=%s result=%s size=%d",
                    job_id,
                    clip_idx,
                    attempt_number,
                    current_crf,
                    current_video_bps,
                    is_two_pass,
                    "success" if encode_res.success else "failed",
                    encode_res.size_bytes,
                )

                if not encode_res.success:
                    if attempt_vaapi:
                        # Fallback to software libvpx-vp9 when VAAPI fails (FR-ENC-08).
                        vaapi_failed_fallback = True
                        log_event(
                            db_path,
                            job_id,
                            "vaapi_fallback",
                            f"clip {clip_idx}: VAAPI failed, falling back to libvpx-vp9",
                            clip_index=clip_idx,
                        )
                        logger.warning(
                            "job %d clip %d VAAPI failed, falling back to software libvpx-vp9",
                            job_id,
                            clip_idx,
                        )
                        part_path.unlink(missing_ok=True)
                        continue

                    # Classify first: act only after we know what kind of
                    # failure this is (RULE-11, FR-FT-04).
                    fault = classify(encode_res.exit_code, encode_res.stderr_tail)
                    log_event(
                        db_path,
                        job_id,
                        "fault_classified",
                        (
                            f"clip {clip_idx}: class={fault.clip_class} "
                            f"exit={encode_res.exit_code} {fault.meaning}"
                        ),
                        clip_index=clip_idx,
                    )
                    logger.error(
                        "job %d clip %d encode failed (class=%s exit=%s): %s\n%s",
                        job_id,
                        clip_idx,
                        fault.clip_class,
                        encode_res.exit_code,
                        fault.meaning,
                        encode_res.stderr_tail,
                    )
                    if fault.clip_class == FaultClass.FATAL_JOB:
                        part_path.unlink(missing_ok=True)
                        update_clip_state(
                            db_path,
                            job_id,
                            clip_idx,
                            ClipState.PENDING,
                            size_attempts=size_attempts,
                            fault_retries=fault_retries,
                            total_encodes=total_encodes,
                            two_pass=is_two_pass,
                            crf=current_crf,
                            error_message=f"fatal job fault: {fault.meaning}",
                            degradation=degradation_state.steps_applied,
                        )
                        set_job_state(db_path, job_id, JobState.PAUSED)
                        raise FatalJobError(
                            what=f"fatal encode error on clip {clip_idx}: {fault.meaning}",
                            meaning="completed clips are intact and the job has been paused",
                            fix=fault.fix or "fix the issue, then open Jobs and choose Resume",
                        )
                    if not fault.retryable:
                        # Permanent clip error: never retry (RULE-14).
                        clip_state = ClipState.FAILED
                        error_msg = f"encode failed: {fault.meaning}"
                        part_path.unlink(missing_ok=True)
                        break
                    if (
                        fault_retries < config.fault_tolerance.fault_retries
                        and fault_retries < MAX_FAULT_RETRIES
                        and total_encodes < config.optimizer.max_total_encodes
                    ):
                        fault_retries += 1
                        delays = config.fault_tolerance.retry_delays_seconds
                        delay = delays[min(fault_retries - 1, len(delays) - 1)] if delays else 0.0
                        if delay > 0:
                            time.sleep(delay)
                        continue

                    clip_state = ClipState.FAILED
                    tail_err = encode_res.stderr_tail or f"exit code {encode_res.exit_code}"
                    error_msg = f"encode failed: {tail_err}"
                    part_path.unlink(missing_ok=True)
                    break

                # RULE-08, RULE-22: verify size before rename, never after
                actual_size = (
                    part_path.stat().st_size if part_path.exists() else encode_res.size_bytes
                )
                if is_oversize(actual_size, config.output.max_size):
                    size_attempts += 1
                    is_two_pass = should_promote_two_pass(
                        size_attempts, config.optimizer.two_pass_fallback
                    )
                    if can_retry_size(
                        size_attempts,
                        total_encodes,
                        config.optimizer.size_attempts,
                        config.optimizer.max_total_encodes,
                    ):
                        current_video_bps = recalculate_bitrate(
                            current_video_bps, actual_size, config.output.target_size_bytes
                        )
                        part_path.unlink(missing_ok=True)
                        continue

                    # Check degradation ladder before declaring FAILED_SIZE (FR-OPT-12)
                    ladder_step = next_degradation_step(
                        degradation_state,
                        config.output.on_oversize,
                        source_w,
                        source_h,
                        source_fps,
                    )
                    if (
                        ladder_step is not None
                        and total_encodes < config.optimizer.max_total_encodes
                    ):
                        degradation_state = ladder_step
                        size_attempts = 0
                        is_two_pass = False
                        part_path.unlink(missing_ok=True)
                        new_h = (
                            degradation_state.target_height
                            if degradation_state.target_height
                            else source_h
                        )
                        new_budget = calculate_budget(
                            duration_us=boundary.duration_us,
                            audio_bps=audio_bps,
                            target_bytes=config.output.target_size_bytes,
                            height=new_h,
                            feasibility_class=feasibility_verdict,
                            crf_start=config.optimizer.crf_start,
                            crf_max=config.optimizer.crf_max,
                        )
                        current_video_bps = new_budget.video_bps
                        current_crf = new_budget.crf
                        continue

                    clip_state = ClipState.FAILED_SIZE
                    error_msg = (
                        f"size {actual_size:,} bytes exceeds hard limit "
                        f"{config.output.max_size:,} after {size_attempts} size attempts"
                    )
                    part_path.unlink(missing_ok=True)
                    break

                # Tier 0 Gate: Container, codecs, resolution, and timing (FR-SPL-08)
                exp_fps = (
                    degradation_state.target_fps if degradation_state.fps_halved else source_fps
                )
                exp_w = degradation_state.target_width if degradation_state.downscaled else source_w
                exp_h = (
                    degradation_state.target_height if degradation_state.downscaled else source_h
                )
                if on_clip_phase:
                    on_clip_phase(clip_idx, "verifying", attempt_number)
                tier0 = verify_clip(
                    clip_path=part_path,
                    max_size_bytes=config.output.max_size,
                    expected_duration=clip_duration_sec,
                    expected_fps=exp_fps,
                    expected_width=exp_w,
                    expected_height=exp_h,
                )
                if not tier0.valid:
                    if tier0.timing_mismatch:
                        if (
                            fault_retries < config.fault_tolerance.fault_retries
                            and total_encodes < config.optimizer.max_total_encodes
                        ):
                            fault_retries += 1
                            delays = config.fault_tolerance.retry_delays_seconds
                            delay = (
                                delays[min(fault_retries - 1, len(delays) - 1)] if delays else 0.0
                            )
                            if delay > 0:
                                time.sleep(delay)
                            part_path.unlink(missing_ok=True)
                            continue

                        # Survived retries -> marks NEEDS_REVIEW per FR-SPL-08
                        clip_state = ClipState.NEEDS_REVIEW
                        error_msg = f"timing mismatch survived retries: {'; '.join(tier0.errors)}"
                        final_size = actual_size
                        break

                    if (
                        fault_retries < config.fault_tolerance.fault_retries
                        and total_encodes < config.optimizer.max_total_encodes
                    ):
                        fault_retries += 1
                        delays = config.fault_tolerance.retry_delays_seconds
                        delay = delays[min(fault_retries - 1, len(delays) - 1)] if delays else 0.0
                        if delay > 0:
                            time.sleep(delay)
                        part_path.unlink(missing_ok=True)
                        continue

                    clip_state = ClipState.FAILED
                    error_msg = f"clip verification failed: {'; '.join(tier0.errors)}"
                    part_path.unlink(missing_ok=True)
                    break

                # Tier 1/2 Quality Gate (FR-OPT-08..10)
                if on_clip_phase:
                    on_clip_phase(clip_idx, "quality", attempt_number)
                q_verdict = check_quality_gate(
                    clip_path=part_path,
                    source_path=probe.input_path,
                    start_us=boundary.start_us,
                    duration_us=boundary.duration_us,
                    config=config.quality,
                    clip_index=clip_idx,
                    target_width=degradation_state.target_width,
                    target_height=degradation_state.target_height,
                )

                if not q_verdict.passed:
                    # Under-use check (FR-OPT-11)
                    if check_underuse(
                        actual_size_bytes=actual_size,
                        target_size_bytes=config.output.target_size_bytes,
                        quality_passed=False,
                        underuse_attempts=underuse_attempts,
                    ):
                        underuse_attempts += 1
                        current_crf = adjust_crf_for_underuse(current_crf)
                        part_path.unlink(missing_ok=True)
                        continue

                    # Failed quality gate without underuse retry -> mark NEEDS_REVIEW (RULE-45)
                    clip_state = ClipState.NEEDS_REVIEW
                    if q_verdict.score is not None and q_verdict.threshold is not None:
                        error_msg = (
                            f"quality gate failed: {q_verdict.metric} score "
                            f"{q_verdict.score:.4f} < threshold {q_verdict.threshold:.4f}"
                        )
                    else:
                        error_msg = q_verdict.error or "quality gate failed"
                    final_size = actual_size
                    break

                # Atomic publish for fully passing clip (RULE-08, fsync + os.replace)
                clip_state = ClipState.COMPLETED
                final_size = actual_size
                break

            # DB commit before filesystem mutation: record clip outcome (RULE-22)
            is_pub = clip_state in (ClipState.COMPLETED, ClipState.NEEDS_REVIEW)
            pub_path = final_path if is_pub else None
            digest = sha256_file(part_path) if is_pub else None
            replace_existing = False
            if is_pub:
                if on_clip_phase:
                    on_clip_phase(clip_idx, "publishing", attempt_number)
                if source_version(source_file) != checked_source:
                    raise UsageError(what=f"source changed during encoding: {source_file}")
                if final_path.exists() or final_path.is_symlink():
                    previous = existing_by_index.get(clip_idx)
                    replace_existing = previous is not None and has_verified_file(
                        final_path, previous
                    )
                    if not replace_existing:
                        if (
                            previous is None
                            or previous.get("sha256") is not None
                            or Path(str(previous.get("output_path"))).name != final_path.name
                            or final_path.is_symlink()
                            or not final_path.is_file()
                            or final_path.stat().st_size != previous.get("size_bytes")
                        ):
                            raise UsageError(
                                what=f"cannot publish clip onto an existing file: {final_path}",
                                fix="move the conflicting file to a safe location before resuming",
                            )
                        # Preserve the previous output of older jobs without a digest.
                        quarantine = Path(
                            tempfile.mkdtemp(prefix=".clipforge-quarantine-", dir=output_dir)
                        )
                        final_path.rename(quarantine / final_path.name)
                atomic_publish(part_path, ready_path)
            update_clip_state(
                db_path,
                job_id,
                clip_idx,
                clip_state,
                output_path=pub_path,
                sha256=digest,
                size_bytes=final_size,
                size_attempts=size_attempts,
                fault_retries=fault_retries,
                total_encodes=total_encodes,
                two_pass=is_two_pass,
                crf=current_crf,
                error_message=error_msg,
                degradation=degradation_state.steps_applied,
                quality_metric=q_verdict.metric if q_verdict else None,
                quality_score=q_verdict.score if q_verdict else None,
                quality_threshold=q_verdict.threshold if q_verdict else None,
            )

            if is_pub:
                try:
                    atomic_publish(ready_path, final_path, replace=replace_existing)
                except FileExistsError as exc:
                    raise UsageError(
                        what=f"cannot publish clip onto an existing file: {final_path}",
                        fix="move the conflicting file to a safe location before resuming",
                    ) from exc

            result = ClipResult(
                index=clip_idx,
                start_us=boundary.start_us,
                duration_us=boundary.duration_us,
                state=clip_state,
                output_path=pub_path,
                size_bytes=final_size,
                size_attempts=size_attempts,
                fault_retries=fault_retries,
                total_encodes=total_encodes,
                two_pass=is_two_pass,
                crf=current_crf,
                error_message=error_msg,
                degradation=degradation_state.steps_applied,
                quality_metric=q_verdict.metric if q_verdict else None,
                quality_score=q_verdict.score if q_verdict else None,
                quality_threshold=q_verdict.threshold if q_verdict else None,
            )
            clip_results.append(result)

            # Keep a portable checkpoint after every clip (FR-LOG-03).
            records.append(_manifest_record(result, digest))
            counts[result.state] += 1
            completed_n = counts[ClipState.COMPLETED]
            failed_n = sum(counts[s] for s in failure_states)
            review_n = counts[ClipState.NEEDS_REVIEW]
            pending_n = plan.clip_count - len(clip_results)
            assert_counter_invariant(plan.clip_count, completed_n, 0, pending_n, failed_n, review_n)
            set_job_counts(db_path, job_id, plan.clip_count, completed_n, failed_n, review_n)
            logger.info(
                "job %d clip %d finished: state=%s size=%d encodes=%d crf=%d",
                job_id,
                result.index,
                result.state.value,
                result.size_bytes,
                result.total_encodes,
                result.crf,
            )

            write_manifest(
                output_dir,
                job_id,
                records,
                input_path=str(plan.input_path.resolve()),
                config_snapshot=cast(dict[str, object], config_snapshot),
                state=job_state.value,
                total_clips=plan.clip_count,
                completed_clips=completed_n,
                failed_clips=failed_n,
                review_clips=review_n,
            )

            if on_clip_done:
                on_clip_done(result)

    except KeyboardInterrupt:
        # First Ctrl+C: clean up the active encode and mark INTERRUPTED.
        # A second Ctrl+C during this cleanup exits immediately (Phase 9).
        interrupted_count += 1
        if interrupted_count >= 2:
            close_logger()
            raise SystemExit(ExitCode.INTERRUPTED.value) from None
        if part_path and part_path.exists():
            part_path.unlink(missing_ok=True)
        if tmp_dir.exists():
            for p in tmp_dir.glob("*.part"):
                p.unlink(missing_ok=True)
            for p in tmp_dir.glob("*_passlog*"):
                p.unlink(missing_ok=True)
        job_state = JobState.INTERRUPTED
        logger.warning("job %d interrupted by user", job_id)
    except Exception:
        close_logger()
        raise

    # Remove temporary directory if empty
    try:
        if tmp_dir.exists() and not any(tmp_dir.iterdir()):
            tmp_dir.rmdir()
    except OSError:
        pass

    completed = counts[ClipState.COMPLETED]
    failed = sum(counts[s] for s in failure_states)
    review = counts[ClipState.NEEDS_REVIEW]

    if job_state not in (JobState.INTERRUPTED, JobState.PAUSED):
        if failed > 0 or review > 0:
            job_state = (
                JobState.COMPLETED_WITH_ISSUES if (completed > 0 or review > 0) else JobState.FAILED
            )
        else:
            job_state = JobState.COMPLETED

    pending_final = plan.clip_count - completed - failed - review
    assert_counter_invariant(plan.clip_count, completed, 0, pending_final, failed, review)

    # Commit final job state to the database
    set_job_state(db_path, job_id, job_state)
    set_job_counts(db_path, job_id, plan.clip_count, completed, failed, review)
    log_event(
        db_path,
        job_id,
        "job_finished",
        f"state={job_state.value} completed={completed} failed={failed} review={review}",
    )

    clip_results.sort(key=lambda result: result.index)
    final_records = sorted(records, key=lambda record: cast(int, record["index"]))
    write_manifest(
        output_dir,
        job_id,
        final_records,
        input_path=str(plan.input_path.resolve()),
        config_snapshot=cast(dict[str, object], config_snapshot),
        state=job_state.value,
        total_clips=plan.clip_count,
        completed_clips=completed,
        failed_clips=failed,
        review_clips=review,
    )
    report_payload = build_job_report(
        job_id=job_id,
        input_path=plan.input_path,
        output_dir=output_dir,
        state=job_state,
        total_clips=plan.clip_count,
        completed_clips=completed,
        failed_clips=failed,
        review_clips=review,
        elapsed_seconds=time.monotonic() - job_started_at,
        clips=final_records,
    )
    write_report(output_dir, report_payload)

    logger.info(
        "job %d finished: state=%s completed=%d failed=%d review=%d elapsed=%.2fs",
        job_id,
        job_state.value,
        completed,
        failed,
        review,
        time.monotonic() - job_started_at,
    )
    close_logger()

    return JobResult(
        input_path=plan.input_path,
        output_dir=output_dir,
        state=job_state,
        clip_results=clip_results,
        total_clips=plan.clip_count,
        completed_clips=completed,
        failed_clips=failed,
        review_clips=review,
    )
