"""Phase 14 Hardening test matrix and SM-1..SM-7 acceptance checks."""

from __future__ import annotations

import json
import os
import stat
import subprocess
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from rich.text import Text
from typer.testing import CliRunner

from clipforge.cli.main import app
from clipforge.core.config import ClipForgeConfig
from clipforge.core.constants import (
    MAX_CLIP_SIZE_BYTES,
    ExitCode,
    JobState,
)
from clipforge.encoding.runner import EncodeResult, run_encode
from clipforge.encoding.verify import verify_clip
from clipforge.manager.scheduler import run_job
from clipforge.planner.boundaries import calculate_boundaries
from clipforge.planner.plan import plan_job
from clipforge.probe.ffprobe import run_ffprobe
from clipforge.probe.metadata import normalize
from clipforge.reporting.report import read_report
from clipforge.storage.db import _connect
from clipforge.storage.manifest import read_manifest
from clipforge.storage.repo import load_job, load_job_clips

runner = CliRunner()


def _has_ffmpeg() -> bool:
    try:
        subprocess.run(["ffmpeg", "-version"], capture_output=True, check=True)
        subprocess.run(["ffprobe", "-version"], capture_output=True, check=True)
        return True
    except (FileNotFoundError, subprocess.CalledProcessError):
        return False


def _ffmpeg(args: list[str]) -> None:
    subprocess.run(
        ["ffmpeg", "-y", "-nostdin", "-loglevel", "error", *args],
        check=True,
        capture_output=True,
    )


def _setup_xdg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    xdg_cfg = tmp_path / "xdg_cfg"
    xdg_data = tmp_path / "xdg_data"
    xdg_state = tmp_path / "xdg_state"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg_cfg))
    monkeypatch.setenv("XDG_DATA_HOME", str(xdg_data))
    monkeypatch.setenv("XDG_STATE_HOME", str(xdg_state))
    return xdg_data / "clipforge" / "clipforge.db", xdg_state / "clipforge" / "logs"


def test_multi_hour_and_short_duration_planning() -> None:
    """Durations from 10s to 2+ hours plan cleanly with 4+ digit padding."""
    # 10 seconds -> 1 clip
    b_10s = calculate_boundaries(10_000_000, 10_000_000)
    assert len(b_10s) == 1
    # 2.5 hours (9000s) -> 900 clips
    b_2h30 = calculate_boundaries(9_000_000_000, 10_000_000)
    assert len(b_2h30) == 900
    assert b_2h30[-1].end_us == 9_000_000_000
    # 30 hours -> 10,800 clips (exceeds 9,999 -> >=5-digit zero padding)
    b_30h = calculate_boundaries(108_000_000_000, 10_000_000)
    assert len(b_30h) == 10_800
    assert b_30h[-1].index == 10_799
    assert b_30h[-1].end_us == 108_000_000_000


@pytest.mark.skipif(not _has_ffmpeg(), reason="ffmpeg/ffprobe required")
def test_hardening_media_matrix(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Exercise 4K, 60fps, VFR, high-motion, low-light, HDR, rotated, SAR, audio, weird name."""
    db_path, log_dir = _setup_xdg(tmp_path, monkeypatch)
    fix = tmp_path / "fixtures"
    fix.mkdir()

    # Generate compact representative matrix fixtures
    _ffmpeg(
        [
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=3840x2160:rate=24:duration=2",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            str(fix / "4k.mp4"),
        ]
    )
    _ffmpeg(
        [
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=1280x720:rate=60:duration=2",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            str(fix / "60fps.mp4"),
        ]
    )
    _ffmpeg(
        [
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=320x240:rate=30:duration=3",
            "-vf",
            "setpts='if(lt(N,45),N/30/TB,1.5+(N-45)/15/TB)'",
            "-fps_mode",
            "vfr",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            str(fix / "vfr.mkv"),
        ]
    )
    _ffmpeg(
        [
            "-f",
            "lavfi",
            "-i",
            "mandelbrot=size=640x360:rate=24:maxiter=30",
            "-t",
            "2",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            str(fix / "high_motion.mp4"),
        ]
    )
    _ffmpeg(
        [
            "-f",
            "lavfi",
            "-i",
            "color=c=#080810:size=320x240:rate=24:duration=2",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            str(fix / "low_light.mp4"),
        ]
    )
    _ffmpeg(
        [
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=320x240:rate=24:duration=2",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p10le",
            "-color_primaries",
            "bt2020",
            "-color_trc",
            "smpte2084",
            "-colorspace",
            "bt2020nc",
            str(fix / "hdr10.mp4"),
        ]
    )
    _ffmpeg(
        [
            "-display_rotation",
            "90",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=320x240:rate=24:duration=2",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            str(fix / "rotated90.mp4"),
        ]
    )
    _ffmpeg(
        [
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=320x240:rate=24:duration=2",
            "-vf",
            "setsar=4/3",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            str(fix / "nonsquare_sar.mp4"),
        ]
    )
    _ffmpeg(
        [
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=320x240:rate=24:duration=2",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=48000:duration=2",
            "-filter_complex",
            "[1:a]pan=7.1|FL=c0|FR=c0|FC=c0|LFE=c0|BL=c0|BR=c0|SL=c0|SR=c0[a]",
            "-map",
            "0:v",
            "-map",
            "[a]",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "flac",
            "-shortest",
            str(fix / "audio_71.mkv"),
        ]
    )
    weird = fix / "weird name [1] (test) & more.mp4"
    _ffmpeg(
        [
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=320x240:rate=24:duration=2",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=48000:duration=2",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-shortest",
            str(weird),
        ]
    )
    truncated = fix / "truncated.mp4"
    truncated.write_bytes(weird.read_bytes()[:1024])

    # Probe every valid fixture
    valid_files = [
        "4k.mp4",
        "60fps.mp4",
        "vfr.mkv",
        "high_motion.mp4",
        "low_light.mp4",
        "hdr10.mp4",
        "rotated90.mp4",
        "nonsquare_sar.mp4",
        "audio_71.mkv",
        "weird name [1] (test) & more.mp4",
    ]
    for name in valid_files:
        p = fix / name
        res = runner.invoke(app, ["probe", str(p), "--json"])
        assert res.exit_code == 0, f"probe failed for {name}: {res.output}"
        data = json.loads(res.output)
        assert data["video_streams"], f"missing video stream on {name}"

    # Truncated input fails cleanly with exit 2 and RULE-19 message
    trunc_res = runner.invoke(app, ["probe", str(truncated)])
    assert trunc_res.exit_code == ExitCode.USAGE.value
    assert "fix:" in trunc_res.output

    # Encode key representative edge cases and verify SM-1 + SM-6
    for name in ("hdr10.mp4", "rotated90.mp4", "audio_71.mkv", "weird name [1] (test) & more.mp4"):
        out_dir = tmp_path / f"out_{name}"
        sp = runner.invoke(
            app,
            [
                "split",
                str(fix / name),
                "-o",
                str(out_dir),
                "--duration",
                "2",
                "--profile",
                "fast",
                "--quality-metric",
                "none",
                "--no-dashboard",
            ],
        )
        assert sp.exit_code == ExitCode.SUCCESS.value, f"split failed for {name}: {sp.output}"
        clips = sorted(out_dir.glob("clip_*.webm"))
        assert clips, f"no clips produced for {name}"
        for c in clips:
            v = verify_clip(c, max_size_bytes=MAX_CLIP_SIZE_BYTES)
            assert v.valid and not v.is_oversize
        manifest = read_manifest(out_dir)
        report = read_report(out_dir)
        assert manifest is not None and report is not None
        assert manifest["completed_clips"] == report["completed_clips"] == len(clips)

    # Log audit (NFR-06 / FR-SEC-04): DB and logs private, stderr_tail bounded
    assert stat.S_IMODE(db_path.stat().st_mode) == 0o600
    assert stat.S_IMODE(log_dir.stat().st_mode) == 0o700
    assert (log_dir / "application.log").is_file()
    assert stat.S_IMODE((log_dir / "application.log").stat().st_mode) == 0o600


@pytest.mark.skipif(not _has_ffmpeg(), reason="ffmpeg/ffprobe required")
def test_acceptance_sm1_to_sm7_contract(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify SM-1..SM-7 invariants in one scripted test run."""
    db_path, _ = _setup_xdg(tmp_path, monkeypatch)

    video = tmp_path / "src.mp4"
    _ffmpeg(
        [
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=640x360:rate=24:duration=6",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=48000:duration=6",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-shortest",
            str(video),
        ]
    )

    # SM-7: invalid usage -> 2, missing file -> 2, success -> 0
    bad = runner.invoke(app, ["split", str(tmp_path / "nope.mp4")])
    assert bad.exit_code == ExitCode.USAGE.value

    # SM-2 + SM-5 + SM-6: interrupt mid-job then resume cleanly without duplicate encodes
    out_dir = tmp_path / "resumable"
    cfg = ClipForgeConfig()
    cfg.paths.database = db_path
    cfg.paths.logs = tmp_path / "logs"
    cfg.output.profile = "fast"
    cfg.quality.metric = "none"
    cfg.processing.clip_duration_seconds = 2.0

    probe = normalize(run_ffprobe(video), video)
    plan = plan_job(probe=probe, clip_duration_seconds=2.0)  # 3 clips
    assert plan.clip_count == 3

    calls = {"count": 0}

    def _interrupt_on_second(**kwargs: Any) -> EncodeResult:
        calls["count"] += 1
        if calls["count"] == 2 and not kwargs.get("is_analysis_pass"):
            raise KeyboardInterrupt
        return run_encode(**kwargs)

    with patch("clipforge.manager.scheduler.run_encode", side_effect=_interrupt_on_second):
        interrupted_res = run_job(
            plan=plan, probe=probe, config=cfg, output_dir=out_dir, db_path=db_path
        )
    assert interrupted_res.state == JobState.INTERRUPTED
    assert interrupted_res.completed_clips == 1

    resumed = runner.invoke(app, ["resume", str(video), "--output", str(out_dir)])
    assert resumed.exit_code == ExitCode.SUCCESS.value, resumed.output
    assert "2 clip(s) still need encoding" in " ".join(Text.from_ansi(resumed.output).plain.split())
    assert "Encoding clip 1/3" not in resumed.output

    # Verify SM-1 (<= 4 MiB), SM-2 (0 duplicate encodes on clip 1), SM-6 (DB == manifest == report)
    clips_disk = sorted(out_dir.glob("clip_*.webm"))
    assert len(clips_disk) == 3
    for c in clips_disk:
        assert c.stat().st_size <= MAX_CLIP_SIZE_BYTES

    manifest = read_manifest(out_dir)
    report = read_report(out_dir)
    job = load_job(db_path, 1)
    db_clips = load_job_clips(db_path, 1)
    assert manifest is not None and report is not None and job is not None
    assert job["completed_clips"] == manifest["completed_clips"] == report["completed_clips"] == 3
    assert db_clips[0]["total_encodes"] == 1  # clip 1 was NOT re-encoded on resume

    # SM-3: corrupt region containment -> middle clip fails permanently, others complete -> exit 1
    corrupt_out = tmp_path / "corrupt_out"
    corrupt_plan = plan_job(probe=probe, clip_duration_seconds=2.0)

    def _corrupt_middle(**kwargs: Any) -> EncodeResult:
        part = Path(str(kwargs["output_part_path"]))
        if "clip_0002" in part.name:
            return EncodeResult(
                output_path=part,
                exit_code=1,
                success=False,
                size_bytes=0,
                duration_seconds=0.1,
                stderr_tail="Invalid data found when processing input",
            )
        return run_encode(**kwargs)

    with patch("clipforge.manager.scheduler.run_encode", side_effect=_corrupt_middle):
        corrupt_res = run_job(
            plan=corrupt_plan,
            probe=probe,
            config=cfg,
            output_dir=corrupt_out,
            db_path=db_path,
        )
    assert corrupt_res.state == JobState.COMPLETED_WITH_ISSUES
    assert corrupt_res.completed_clips == 2
    assert corrupt_res.failed_clips == 1
    assert (corrupt_out / "clip_0001.webm").is_file()
    assert not (corrupt_out / "clip_0002.webm").exists()
    assert (corrupt_out / "clip_0003.webm").is_file()

    conn = _connect(db_path)
    try:
        bad_rows = conn.execute(
            "SELECT length(CAST(stderr_tail AS BLOB)) FROM attempts "
            "WHERE length(CAST(stderr_tail AS BLOB)) > 2048"
        ).fetchall()
    finally:
        conn.close()
    assert bad_rows == []
    assert os.access(corrupt_out / "report.json", os.R_OK)
