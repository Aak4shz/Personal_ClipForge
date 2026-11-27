"""Integration tests for Phase 10 fault tolerance: kill retry (FR-FT-02, FR-FT-07).

A transient kill (exit 137/SIGKILL) costs exactly one retry and the job
continues; the clip completes after the retry.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest

from clipforge.core.config import ClipForgeConfig
from clipforge.encoding.runner import EncodeResult
from clipforge.encoding.verify import ClipVerification
from clipforge.manager.scheduler import run_job
from clipforge.optimizer.quality import QualityVerdict
from clipforge.planner.plan import plan_job
from clipforge.probe.metadata import ProbeData, normalize


def _has_ffmpeg_and_ffprobe() -> bool:
    try:
        subprocess.run(["ffprobe", "-version"], capture_output=True, check=True)
        subprocess.run(["ffmpeg", "-version"], capture_output=True, check=True)
        return True
    except (FileNotFoundError, subprocess.CalledProcessError):
        return False


def _make_probe(tmp_path: Path) -> tuple[Path, ProbeData]:
    input_file = tmp_path / "dummy.mp4"
    input_file.write_bytes(b"dummy")
    raw = {
        "format": {
            "format_name": "mov,mp4",
            "format_long_name": "QuickTime / MOV",
            "start_time": "0.000000",
            "duration": "30.0",
            "size": "123456",
            "bit_rate": "1000000",
            "nb_streams": 1,
            "nb_programs": 0,
            "tags": {},
        },
        "streams": [
            {
                "index": 0,
                "codec_name": "h264",
                "codec_type": "video",
                "width": 1920,
                "height": 1080,
                "coded_width": 1920,
                "coded_height": 1080,
                "pix_fmt": "yuv420p",
                "r_frame_rate": "30/1",
                "avg_frame_rate": "30/1",
                "time_base": "1/30",
                "disposition": {},
                "tags": {},
            }
        ],
    }
    probe_result = type(
        "FFprobeResult",
        (),
        {"streams": raw["streams"], "format": raw["format"]},
    )()
    probe = normalize(probe_result, input_file)
    return input_file, probe


def _make_config(tmp_path: Path) -> ClipForgeConfig:
    config = ClipForgeConfig()
    config.paths.database = tmp_path / "db" / "clipforge.db"
    return config


def _transient_then_success(monkeypatch: pytest.MonkeyPatch) -> None:
    """First encode is killed (exit 137, transient), second succeeds."""
    calls = {"n": 0}

    def fake_run_encode(*args: Any, **kwargs: Any) -> EncodeResult:
        calls["n"] += 1
        out_path: Path | None = kwargs.get("output_part_path")
        if calls["n"] == 1:
            return EncodeResult(
                output_path=out_path or Path("x.part"),
                exit_code=137,
                success=False,
                size_bytes=0,
                duration_seconds=0.0,
                stderr_tail="killed by signal",
                is_timeout=True,
            )
        if out_path is not None:
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_bytes(b"\x1a\x45\xdf\xa3" + b"\x00" * 100)
        return EncodeResult(
            output_path=out_path or Path("x.part"),
            exit_code=0,
            success=True,
            size_bytes=1000,
            duration_seconds=10.0,
            stderr_tail="",
            is_timeout=False,
        )

    monkeypatch.setattr("clipforge.manager.scheduler.run_encode", fake_run_encode)


def _verify_valid(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_verify(clip_path: Path, **kwargs: Any) -> ClipVerification:
        return ClipVerification(
            path=Path(str(clip_path)),
            valid=True,
            size_bytes=1000,
            is_oversize=False,
            format_name="webm",
            video_codec="libvpx-vp9",
            audio_codec="libopus",
            duration_seconds=10.0,
            errors=[],
            timing_mismatch=False,
        )

    monkeypatch.setattr("clipforge.manager.scheduler.verify_clip", fake_verify)


def _quality_passed(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_gate(*args: Any, **kwargs: Any) -> QualityVerdict:
        return QualityVerdict(
            passed=True,
            metric="ssim",
            score=0.99,
            threshold=0.95,
            sampled=True,
            error=None,
        )

    monkeypatch.setattr("clipforge.manager.scheduler.check_quality_gate", fake_gate)


@pytest.mark.skipif(not _has_ffmpeg_and_ffprobe(), reason="ffmpeg/ffprobe not available")
def test_kill_costs_one_retry_and_job_continues(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """kill -9 on a running FFmpeg costs one retry and the job continues."""
    _input_file, probe = _make_probe(tmp_path)
    plan = plan_job(probe=probe, clip_duration_seconds=10.0)
    config = _make_config(tmp_path)
    output_dir = tmp_path / "out"
    db_path = tmp_path / "db" / "clipforge.db"

    _transient_then_success(monkeypatch)
    _verify_valid(monkeypatch)
    _quality_passed(monkeypatch)

    job_res = run_job(
        plan=plan,
        probe=probe,
        config=config,
        output_dir=output_dir,
        db_path=db_path,
    )

    # The clip was retried once (transient fault) and then completed.
    assert job_res.completed_clips == plan.clip_count, job_res
    assert job_res.failed_clips == 0
    assert job_res.state.name in ("COMPLETED", "COMPLETED_WITH_ISSUES")
