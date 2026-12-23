"""Unit tests covering path safety, log bounds/permissions, reporting, and recovery helpers."""

from __future__ import annotations

import json
import logging
import stat
from pathlib import Path
from unittest.mock import patch

import pytest
from rich.console import Console

from clipforge.core.config import ClipForgeConfig
from clipforge.core.constants import ClipState, ExitCode, JobState
from clipforge.core.errors import FatalJobError, UsageError
from clipforge.encoding.runner import EncodeResult
from clipforge.manager.recovery import config_from_snapshot, plan_from_snapshot
from clipforge.manager.scheduler import run_job
from clipforge.monitoring.logs import bound_stderr_tail, configure_job_logger
from clipforge.planner.plan import plan_job
from clipforge.probe.ffprobe import FFprobeResult
from clipforge.probe.metadata import normalize
from clipforge.reporting.report import build_job_report, read_report, write_report
from clipforge.reporting.summary import render_terminal_summary
from clipforge.storage.db import _connect
from clipforge.storage.job_metadata import MetadataError
from clipforge.storage.manifest import read_manifest
from clipforge.storage.repo import load_job, load_job_clips
from clipforge.storage.schema import init_schema
from clipforge.utils.hashing import fingerprints_match, sha256_file
from clipforge.utils.paths import (
    ensure_contained_path,
    ensure_private_dir,
    validate_output_dir,
)


def _make_probe(input_path: Path, duration: float = 20.0) -> object:
    raw = FFprobeResult(
        format={"format_name": "mov,mp4", "duration": str(duration), "size": "1000000"},
        streams=[
            {
                "index": 0,
                "codec_type": "video",
                "codec_name": "h264",
                "width": 1920,
                "height": 1080,
                "avg_frame_rate": "30/1",
                "r_frame_rate": "30/1",
                "pix_fmt": "yuv420p",
            },
            {
                "index": 1,
                "codec_type": "audio",
                "codec_name": "aac",
                "channels": 2,
                "sample_rate": "48000",
            },
        ],
    )
    return normalize(raw, input_path)


def test_private_permissions_and_db(tmp_path: Path) -> None:
    d = tmp_path / "priv_dir"
    ensure_private_dir(d)
    assert stat.S_IMODE(d.stat().st_mode) == 0o700

    db_path = tmp_path / "state" / "jobs.db"
    conn = _connect(db_path)
    try:
        init_schema(conn)
    finally:
        conn.close()
    assert stat.S_IMODE(db_path.parent.stat().st_mode) == 0o700
    assert stat.S_IMODE(db_path.stat().st_mode) == 0o600

    db_path.parent.chmod(0o750)
    db_path.chmod(0o640)
    _connect(db_path).close()
    assert stat.S_IMODE(db_path.parent.stat().st_mode) == 0o750
    assert stat.S_IMODE(db_path.stat().st_mode) == 0o600


def test_database_and_logs_reject_unsafe_paths(tmp_path: Path) -> None:
    shared = tmp_path / "shared"
    shared.mkdir()
    alias = tmp_path / "alias"
    alias.symlink_to(shared, target_is_directory=True)
    with pytest.raises(UsageError):
        _connect(alias / "new" / "jobs.db")
    assert not (shared / "new").exists()

    original = tmp_path / "keep"
    original.write_text("keep", encoding="utf-8")
    (shared / "jobs.db-wal").symlink_to(original)
    with pytest.raises(UsageError):
        _connect(shared / "jobs.db")
    (shared / "application.log").symlink_to(original)
    with pytest.raises(UsageError):
        configure_job_logger(shared, job_id=1)
    assert original.read_text(encoding="utf-8") == "keep"


def test_path_containment_and_output_overlap(tmp_path: Path) -> None:
    root = tmp_path / "out"
    root.mkdir()
    ok = ensure_contained_path(root, root / "clip_0001.webm")
    assert ok.parent == root.resolve()

    with pytest.raises(UsageError):
        ensure_contained_path(root, tmp_path / "escape.webm")

    video_mp4 = tmp_path / "clip.mp4"
    video_mp4.write_bytes(b"mp4")
    with pytest.raises(UsageError):
        validate_output_dir(video_mp4, video_mp4)
    in_dir = tmp_path / "in_dir"
    in_dir.mkdir()
    with pytest.raises(UsageError):
        validate_output_dir(in_dir, in_dir / "sub")

    video_webm = tmp_path / "src" / "movie.webm"
    video_webm.parent.mkdir()
    video_webm.write_bytes(b"webm")
    with pytest.raises(UsageError):
        validate_output_dir(video_webm, video_webm.parent)


def test_hashing_and_fingerprints_match(tmp_path: Path) -> None:
    f = tmp_path / "video.mp4"
    f.write_bytes(b"hello clipforge")
    digest = sha256_file(f)
    fp_dict: dict[str, int | str] = {"size_bytes": len(b"hello clipforge"), "sha256": digest}

    assert fingerprints_match(fp_dict, fp_dict)
    assert fingerprints_match(digest, fp_dict)
    assert fingerprints_match(None, fp_dict)
    assert not fingerprints_match("deadbeef", fp_dict)
    assert not fingerprints_match({"size_bytes": 1, "sha256": digest}, fp_dict)


def test_log_bounds_rotation_and_permissions(tmp_path: Path) -> None:
    big = ("a" * 3000) + ("b" * 2048)
    bounded = bound_stderr_tail(big, max_bytes=2048)
    assert len(bounded.encode("utf-8")) == 2048
    assert bounded == "b" * 2048

    log_dir = tmp_path / "logs"
    logger, close_fn = configure_job_logger(log_dir, job_id=7)
    try:
        logger.info("info message")
        logger.error("error message")
        assert len(logger.handlers) == 3
        for handler in logger.handlers:
            assert isinstance(handler, logging.handlers.RotatingFileHandler)
    finally:
        close_fn()

    assert logger.handlers == []
    assert stat.S_IMODE(log_dir.stat().st_mode) == 0o700
    assert stat.S_IMODE((log_dir / "jobs").stat().st_mode) == 0o700
    for fname in ("application.log", "errors.log", "jobs/job_0007.log"):
        p = log_dir / fname
        assert p.is_file()
        assert stat.S_IMODE(p.stat().st_mode) == 0o600

    log_dir.chmod(0o750)
    app_log = log_dir / "application.log"
    app_log.chmod(0o640)
    logger, close_fn = configure_job_logger(log_dir, job_id=7)
    try:
        assert stat.S_IMODE(log_dir.stat().st_mode) == 0o750
        assert stat.S_IMODE(app_log.stat().st_mode) == 0o600
        handler = logger.handlers[0]
        assert isinstance(handler, logging.handlers.RotatingFileHandler)
        handler.doRollover()
        assert stat.S_IMODE(app_log.stat().st_mode) == 0o600
        assert stat.S_IMODE((log_dir / "application.log.1").stat().st_mode) == 0o600
    finally:
        close_fn()


def test_manifest_validates_version_types_and_size(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "manifest.json"
    assert read_manifest(tmp_path) is None
    valid = {"job_id": 1, "clip_count": 1, "clips": [{"index": 1, "state": "COMPLETED"}]}
    path.write_text(json.dumps(valid), encoding="utf-8")
    assert read_manifest(tmp_path) == valid

    for invalid in (
        {**valid, "schema_version": 2},
        {**valid, "clips": [{"index": 1, "state": "COMPLETED", "size_attempts": "1"}]},
    ):
        path.write_text(json.dumps(invalid), encoding="utf-8")
        with pytest.raises(MetadataError, match="invalid job metadata"):
            read_manifest(tmp_path)

    monkeypatch.setattr("clipforge.storage.job_metadata.MAX_METADATA_BYTES", 4)
    with pytest.raises(MetadataError, match="at most"):
        read_manifest(tmp_path)


def test_report_build_write_read_and_summary(tmp_path: Path) -> None:
    in_path = tmp_path / "movie.mp4"
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    clips = [
        {
            "index": 1,
            "state": ClipState.COMPLETED.value,
            "size_bytes": 1_500_000,
            "total_encodes": 2,
            "degradation": ["fps_halved"],
            "error_message": None,
        },
        {
            "index": 2,
            "state": ClipState.FAILED.value,
            "size_bytes": 0,
            "total_encodes": 1,
            "degradation": [],
            "error_message": "corrupt frame",
        },
    ]
    report = build_job_report(
        job_id=3,
        input_path=in_path,
        output_dir=out_dir,
        state=JobState.COMPLETED_WITH_ISSUES,
        total_clips=2,
        completed_clips=1,
        failed_clips=1,
        review_clips=0,
        elapsed_seconds=12.345,
        clips=clips,
    )
    assert report["expected_clips"] == 2
    assert report["total_encodes"] == 3
    assert report["degraded_clips"] == 1
    assert report["largest_clip"] == {"index": 1, "size_bytes": 1_500_000, "path": None}
    assert "Open Jobs, select this job, then choose Retry." in str(report["recovery_action"])

    report_file = write_report(out_dir, report)
    assert report_file.is_file()
    loaded = read_report(out_dir)
    assert loaded == report

    console = Console(record=True)
    render_terminal_summary(
        console,
        output_dir=out_dir,
        state=JobState.COMPLETED_WITH_ISSUES,
        total_clips=2,
        completed_clips=1,
        failed_clips=1,
        review_clips=0,
    )
    text = console.export_text()
    assert "next:" in text
    assert "Open Jobs, select this job, then choose Retry." in text


def test_recovery_snapshot_restores_plan_and_config(tmp_path: Path) -> None:
    in_path = tmp_path / "sample.mp4"
    in_path.write_bytes(b"video")
    probe = _make_probe(in_path, duration=60.0)
    snapshot = {
        "processing": {
            "clip_duration_seconds": 15.0,
            "tail_policy": "keep",
            "min_tail_seconds": 2.0,
        },
        "output": {
            "profile": "fast",
            "max_size": "2MiB",
            "on_oversize": "fps",
            "audio_channels": "stereo",
        },
        "quality": {
            "metric": "psnr",
            "ssim_min": 0.96,
            "vmaf_min": 80.0,
            "sample_every": 2,
        },
        "performance": {
            "ffmpeg_threads": 2,
            "hw_accel": "off",
        },
        "range": {"start_us": 10_000_000, "end_us": 40_000_000},
    }

    cfg = config_from_snapshot(snapshot)
    assert cfg.processing.clip_duration_seconds == 15.0
    assert cfg.output.profile == "fast"
    assert cfg.output.max_size == 2 * 1024 * 1024
    assert cfg.quality.metric == "psnr"

    plan = plan_from_snapshot(probe, snapshot, cfg)  # type: ignore[arg-type]
    assert plan.clip_count == 2
    assert plan.boundaries[0].start_us == 10_000_000
    assert plan.boundaries[1].end_us == 40_000_000


def test_scheduler_fatal_job_pauses_and_cleans_part(tmp_path: Path) -> None:
    in_path = tmp_path / "video.mp4"
    in_path.write_bytes(b"fake video bytes")
    out_dir = tmp_path / "out"
    db_path = tmp_path / "db" / "jobs.db"
    cfg = ClipForgeConfig()
    cfg.paths.database = db_path
    cfg.paths.logs = tmp_path / "logs"

    probe = _make_probe(in_path, duration=10.0)
    plan = plan_job(probe=probe, clip_duration_seconds=10.0)  # type: ignore[arg-type]

    def _fake_encode(**kwargs: object) -> EncodeResult:
        part = kwargs["output_part_path"]
        assert isinstance(part, Path)
        part.parent.mkdir(parents=True, exist_ok=True)
        part.write_bytes(b"partial")
        return EncodeResult(
            output_path=part,
            success=False,
            exit_code=1,
            size_bytes=0,
            duration_seconds=0.1,
            stderr_tail="Permission denied\n" + ("z" * 4000),
        )

    with (
        patch("clipforge.manager.scheduler.assert_disk_fit"),
        patch("clipforge.manager.scheduler.run_encode", side_effect=_fake_encode),
        pytest.raises(FatalJobError) as exc_info,
    ):
        run_job(
            plan=plan,
            probe=probe,  # type: ignore[arg-type]
            config=cfg,
            output_dir=out_dir,
            db_path=db_path,
        )

    assert exc_info.value.fix
    job = load_job(db_path, 1)
    assert job is not None
    assert job["state"] == JobState.PAUSED.value
    clips = load_job_clips(db_path, 1)
    assert clips[0]["state"] == ClipState.PENDING.value
    assert not list((out_dir / ".clipforge_tmp").glob("*.part"))
    # Verify stderr_tail stored in DB attempts is capped <= 2048 bytes (RULE-18)
    conn = _connect(db_path)
    try:
        rows = conn.execute("SELECT stderr_tail FROM attempts").fetchall()
    finally:
        conn.close()
    assert rows and all(len((r[0] or "").encode("utf-8")) <= 2048 for r in rows)


def test_scheduler_writes_full_manifest_and_report(tmp_path: Path) -> None:
    in_path = tmp_path / "video.mp4"
    in_path.write_bytes(b"fake video bytes")
    out_dir = tmp_path / "out"
    db_path = tmp_path / "db" / "jobs.db"
    cfg = ClipForgeConfig()
    cfg.paths.database = db_path
    cfg.paths.logs = tmp_path / "logs"
    cfg.quality.metric = "none"
    cfg.output.profile = "fast"

    probe = _make_probe(in_path, duration=10.0)
    plan = plan_job(probe=probe, clip_duration_seconds=10.0)  # type: ignore[arg-type]

    def _fake_encode(**kwargs: object) -> EncodeResult:
        part = kwargs["output_part_path"]
        assert isinstance(part, Path)
        part.parent.mkdir(parents=True, exist_ok=True)
        part.write_bytes(b"valid_webm_bytes")
        return EncodeResult(
            output_path=part,
            success=True,
            exit_code=0,
            size_bytes=16,
            duration_seconds=0.5,
            stderr_tail="",
        )

    class _FakeVerify:
        valid = True
        is_oversize = False
        errors: tuple[str, ...] = ()

    with (
        patch("clipforge.manager.scheduler.assert_disk_fit"),
        patch("clipforge.manager.scheduler.run_encode", side_effect=_fake_encode),
        patch("clipforge.manager.scheduler.verify_clip", return_value=_FakeVerify()),
    ):
        res = run_job(
            plan=plan,
            probe=probe,  # type: ignore[arg-type]
            config=cfg,
            output_dir=out_dir,
            db_path=db_path,
        )

    assert res.state == JobState.COMPLETED
    manifest = read_manifest(out_dir)
    assert manifest is not None
    assert manifest["total_clips"] == 1
    assert manifest["completed_clips"] == 1
    clips = manifest["clips"]
    assert isinstance(clips, list) and isinstance(clips[0], dict)
    assert clips[0]["sha256"]
    assert clips[0]["start_us"] == 0
    assert clips[0]["duration_us"] == 10_000_000

    report = read_report(out_dir)
    assert report is not None
    assert report["expected_clips"] == 1
    assert report["completed_clips"] == 1
    assert report["state"] == JobState.COMPLETED.value
    assert ExitCode.SUCCESS.value == 0
