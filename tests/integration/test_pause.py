"""Integration test for cooperative pause between clips (Phase 12, FR-DASH-02)."""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

import pytest

from clipforge.core.config import ClipForgeConfig
from clipforge.core.constants import ClipState, JobState
from clipforge.encoding.runner import EncodeResult
from clipforge.encoding.verify import ClipVerification
from clipforge.manager.scheduler import ClipResult, run_job
from clipforge.optimizer.quality import QualityVerdict
from clipforge.planner.plan import plan_job
from clipforge.probe.ffprobe import FFprobeResult
from clipforge.probe.metadata import ProbeData, normalize
from clipforge.storage.db import _connect
from clipforge.storage.repo import create_job, load_job, load_job_clips, set_job_state
from clipforge.storage.schema import init_schema


def _make_probe(tmp_path: Path) -> tuple[Path, ProbeData]:
    input_file = tmp_path / "dummy.mp4"
    input_file.write_bytes(b"dummy")
    raw: dict[str, Any] = {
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
                "duration": "30.0",
                "nb_frames": "900",
            }
        ],
    }
    probe_result = FFprobeResult(
        streams=cast(list[dict[str, object]], raw["streams"]),
        format=cast(dict[str, object], raw["format"]),
    )
    return input_file, normalize(probe_result, input_file)


def _fake_encoder(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_run_encode(*args: Any, **kwargs: Any) -> EncodeResult:
        out_path: Path | None = kwargs.get("output_part_path")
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
        )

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
        )

    def fake_gate(*args: Any, **kwargs: Any) -> QualityVerdict:
        return QualityVerdict(
            passed=True,
            metric="ssim",
            score=0.99,
            threshold=0.95,
            sampled=True,
        )

    monkeypatch.setattr("clipforge.manager.scheduler.run_encode", fake_run_encode)
    monkeypatch.setattr("clipforge.manager.scheduler.verify_clip", fake_verify)
    monkeypatch.setattr("clipforge.manager.scheduler.check_quality_gate", fake_gate)


def test_pause_between_clips_finishes_active_clip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A PAUSED job row stops the loop after the active clip; the rest stay pending."""
    _fake_encoder(monkeypatch)
    db_path = tmp_path / "db" / "clipforge.db"
    db_path.parent.mkdir(parents=True)
    with _connect(db_path) as conn:
        init_schema(conn)

    input_file, probe = _make_probe(tmp_path)
    plan = plan_job(probe=probe, clip_duration_seconds=10.0)
    config = ClipForgeConfig()
    config.paths.database = db_path
    out_dir = tmp_path / "out"

    job_id = create_job(db_path, input_file, out_dir, {"processing": {}, "output": {}})
    set_job_state(db_path, job_id, JobState.PROCESSING)

    def on_done(result: ClipResult) -> None:
        if result.index == 1:
            set_job_state(db_path, job_id, JobState.PAUSED)

    job_res = run_job(
        plan=plan,
        probe=probe,
        config=config,
        output_dir=out_dir,
        db_path=db_path,
        job_id=job_id,
        on_clip_done=on_done,
    )

    assert job_res.state == JobState.PAUSED
    assert job_res.completed_clips == 1
    assert job_res.total_clips == 3

    row = load_job(db_path, job_id)
    assert row is not None and row["state"] == JobState.PAUSED.value

    clips = load_job_clips(db_path, job_id)
    assert {cast(int, c["index"]): c["state"] for c in clips} == {
        1: ClipState.COMPLETED.value
    }, "only the active clip finished; clips 2 and 3 must not start"
