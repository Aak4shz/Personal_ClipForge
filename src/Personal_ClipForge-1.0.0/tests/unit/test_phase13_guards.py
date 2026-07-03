"""Unit tests for Phase 13 guards, VAAPI, and recommendation (FR-BEN-02, FR-ENC-08, NFR-03/05)."""

from __future__ import annotations

import subprocess
from fractions import Fraction
from pathlib import Path

import pytest
from typer.testing import CliRunner

from clipforge.cli.commands.doctor import collect
from clipforge.cli.main import app
from clipforge.core.config import (
    BenchmarkMeasurement,
    ClipForgeConfig,
    load_config,
    recommend_performance_settings,
)
from clipforge.core.constants import ClipState, JobState
from clipforge.encoding.builder import build_encode_command
from clipforge.encoding.runner import EncodeResult, detect_vaapi_device
from clipforge.encoding.verify import ClipVerification
from clipforge.monitoring.sampler import (
    apply_ram_guard,
    read_max_temperature_celsius,
    wait_for_thermal_cooldown,
)
from clipforge.optimizer.quality import QualityVerdict
from clipforge.planner.plan import plan_job
from clipforge.probe.metadata import FormatInfo, ProbeData, VideoStreamInfo


def _make_probe(input_path: Path) -> ProbeData:
    return ProbeData(
        input_path=input_path,
        format=FormatInfo(
            format_name="mp4",
            format_long_name="MP4",
            start_time=0.0,
            duration=10.0,
            size=5_000_000,
            bit_rate=4_000_000,
            nb_streams=1,
            nb_programs=0,
            tags={},
        ),
        video_streams=[
            VideoStreamInfo(
                index=0,
                codec_name="h264",
                codec_long_name="H.264",
                profile="High",
                width=1920,
                height=1080,
                coded_width=1920,
                coded_height=1080,
                display_aspect_ratio="16:9",
                sample_aspect_ratio="1:1",
                pix_fmt="yuv420p",
                bits_per_raw_sample=8,
                color_space=None,
                color_range=None,
                color_primaries=None,
                color_transfer=None,
                r_frame_rate=Fraction(30, 1),
                avg_frame_rate=Fraction(30, 1),
                time_base=Fraction(1, 90000),
                start_pts=0,
                start_time=0.0,
                duration_ts=900_000,
                duration=10.0,
                nb_frames=300,
                is_vfr=False,
                disposition={},
                tags={},
                rotation=0,
                display_width=1920,
                display_height=1080,
            )
        ],
        audio_streams=[],
    )


def test_ram_guard_normal_vs_throttled_NFR_03() -> None:
    """apply_ram_guard reduces threads and lag_in_frames only under RAM pressure."""
    healthy = apply_ram_guard(4, 25, max_ram_mb=1500, available_mb=4096.0, process_rss_mb=200.0)
    assert not healthy.throttled
    assert healthy.threads == 4
    assert healthy.lag_in_frames == 25

    low_avail = apply_ram_guard(4, 25, max_ram_mb=1500, available_mb=900.0, process_rss_mb=200.0)
    assert low_avail.throttled
    assert low_avail.threads == 2
    assert low_avail.lag_in_frames == 8

    high_rss = apply_ram_guard(1, 6, max_ram_mb=1500, available_mb=4096.0, process_rss_mb=1500.0)
    assert high_rss.throttled
    assert high_rss.threads == 1
    assert high_rss.lag_in_frames == 6


def test_thermal_read_and_pause_NFR_05(tmp_path: Path) -> None:
    """Thermal monitor reads max millidegree zone and waits until cooled."""
    z0 = tmp_path / "thermal_zone0"
    z1 = tmp_path / "thermal_zone1"
    z0.mkdir()
    z1.mkdir()
    (z0 / "temp").write_text("55000\n", encoding="utf-8")
    (z1 / "temp").write_text("92500\n", encoding="utf-8")

    assert read_max_temperature_celsius(tmp_path) == 92.5

    disabled = wait_for_thermal_cooldown(0, thermal_root=tmp_path)
    assert not disabled.paused
    assert disabled.cooled

    pauses: list[float] = []

    def _cool_on_sleep(_sec: float) -> None:
        (z1 / "temp").write_text("81000\n", encoding="utf-8")

    res = wait_for_thermal_cooldown(
        90,
        thermal_root=tmp_path,
        poll_interval=1.0,
        max_wait_seconds=5.0,
        sleep_fn=_cool_on_sleep,
        on_pause=pauses.append,
    )
    assert res.paused
    assert res.cooled
    assert res.temperature_c == 81.0
    assert pauses == [92.5]


def test_builder_vaapi_and_lag_override_FR_ENC_08() -> None:
    """VAAPI build uses vp9_vaapi and omits libvpx-vp9 flags; software honors lag override."""
    vaapi_cmd = build_encode_command(
        input_path=Path("/in.mp4"),
        output_part_path=Path("/out.webm.part"),
        start_us=0,
        duration_us=5_000_000,
        video_bps=2_000_000,
        use_vaapi=True,
        vaapi_device=Path("/dev/dri/renderD128"),
    )
    assert "-vaapi_device" in vaapi_cmd
    assert "/dev/dri/renderD128" in vaapi_cmd
    assert vaapi_cmd[vaapi_cmd.index("-c:v") + 1] == "vp9_vaapi"
    assert "format=nv12,hwupload" in vaapi_cmd[vaapi_cmd.index("-vf") + 1]
    for sw_flag in ("-deadline", "-cpu-used", "-lag-in-frames", "-crf", "-pass"):
        assert sw_flag not in vaapi_cmd

    sw_cmd = build_encode_command(
        input_path=Path("/in.mp4"),
        output_part_path=Path("/out.webm.part"),
        start_us=0,
        duration_us=5_000_000,
        video_bps=2_000_000,
        threads=2,
        lag_in_frames=8,
    )
    assert sw_cmd[sw_cmd.index("-threads") + 1] == "2"
    assert sw_cmd[sw_cmd.index("-lag-in-frames") + 1] == "8"


def test_recommend_performance_settings_preserves_defaults_FR_BEN_02() -> None:
    """Recommendation chooses optimal profile/threads without mutating defaults (D12)."""
    defaults = ClipForgeConfig()
    assert defaults.output.profile == "balanced"
    assert defaults.performance.ffmpeg_threads == 3
    assert defaults.performance.hw_accel == "off"

    rec = recommend_performance_settings(
        [
            BenchmarkMeasurement("fast", 2, 5.0, 2.0, 100_000, 300.0),
            BenchmarkMeasurement("balanced", 2, 5.0, 4.0, 95_000, 400.0),
            BenchmarkMeasurement("balanced", 3, 5.0, 3.5, 95_000, 450.0),
            BenchmarkMeasurement("balanced", 4, 5.0, 3.45, 95_000, 480.0),
            BenchmarkMeasurement("best", 3, 5.0, 15.0, 90_000, 600.0),
        ]
    )
    assert rec.profile == "balanced"
    assert rec.ffmpeg_threads == 3  # within 5% of 4-thread speed, picks fewer threads


def test_doctor_reports_vp9_vaapi_encoder_FR_BEN_01() -> None:
    """doctor.collect surfaces vp9_vaapi as an optional component."""

    def _runner(argv: list[str]) -> subprocess.CompletedProcess[str]:
        cmd = " ".join(argv)
        if "-encoders" in cmd:
            out = " V....D libvpx-vp9\n V....D vp9_vaapi\n A....D libopus\n"
        elif "-hwaccels" in cmd:
            out = "Hardware acceleration methods:\nvaapi\n"
        else:
            out = "ok\n"
        return subprocess.CompletedProcess(argv, 0, stdout=out, stderr="")

    by_name = {c.name: c for c in collect(_runner)}
    assert "vp9_vaapi encoder" in by_name
    assert by_name["vp9_vaapi encoder"].present is True
    assert by_name["vp9_vaapi encoder"].required is False


def test_detect_vaapi_device_FR_ENC_08(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """detect_vaapi_device returns None when absent and prefers renderD128 when ready."""
    assert detect_vaapi_device(tmp_path / "missing") is None

    dri = tmp_path / "dri"
    dri.mkdir()
    (dri / "renderD129").touch()
    (dri / "renderD128").touch()

    def _fake_run(argv: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        if "-hwaccels" in argv:
            return subprocess.CompletedProcess(argv, 0, stdout="vaapi\n", stderr="")
        return subprocess.CompletedProcess(argv, 0, stdout="vp9_vaapi\n", stderr="")

    monkeypatch.setattr("clipforge.encoding.runner.subprocess.run", _fake_run)
    assert detect_vaapi_device(dri) == dri / "renderD128"


def test_scheduler_vaapi_fallback_ram_and_thermal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Scheduler runs thermal wait, applies RAM guard, and falls back from VAAPI to software."""
    from clipforge.manager.scheduler import run_job
    from clipforge.monitoring.sampler import ResourceGuardDecision, ThermalPauseResult

    input_file = tmp_path / "input.mp4"
    input_file.write_bytes(b"fake-video-bytes")
    out_dir = tmp_path / "out"
    db_path = tmp_path / "db" / "clipforge.db"
    probe = _make_probe(input_file)
    plan = plan_job(probe=probe, clip_duration_seconds=10.0)
    cfg = load_config(
        overrides={
            "performance.hw_accel": "auto",
            "performance.ffmpeg_threads": 4,
            "performance.thermal_pause_celsius": 85,
            "quality.metric": "none",
        }
    )

    thermal_calls: list[int] = []
    seen_cmds: list[list[str]] = []

    def _fake_thermal(threshold: int, **_kw: object) -> ThermalPauseResult:
        thermal_calls.append(threshold)
        return ThermalPauseResult(paused=True, cooled=True, temperature_c=79.0)

    def _fake_ram_guard(threads: int, lag_in_frames: int, max_ram_mb: int) -> ResourceGuardDecision:
        return ResourceGuardDecision(
            threads=max(1, threads // 2),
            lag_in_frames=min(lag_in_frames, 8),
            throttled=True,
            reason="test pressure",
        )

    def _fake_encode(
        cmd: list[str], output_part_path: Path, **_kw: object
    ) -> EncodeResult:
        seen_cmds.append(cmd)
        if "vp9_vaapi" in cmd:
            return EncodeResult(
                output_path=output_part_path,
                exit_code=1,
                success=False,
                size_bytes=0,
                duration_seconds=0.1,
                stderr_tail="vaapi init failed",
            )
        output_part_path.parent.mkdir(parents=True, exist_ok=True)
        output_part_path.write_bytes(b"webm-data" * 100)
        return EncodeResult(
            output_path=output_part_path,
            exit_code=0,
            success=True,
            size_bytes=900,
            duration_seconds=0.2,
            stderr_tail="",
        )

    monkeypatch.setattr(
        "clipforge.manager.scheduler.detect_vaapi_device",
        lambda: Path("/dev/dri/renderD128"),
    )
    monkeypatch.setattr("clipforge.manager.scheduler.wait_for_thermal_cooldown", _fake_thermal)
    monkeypatch.setattr("clipforge.manager.scheduler.apply_ram_guard", _fake_ram_guard)
    monkeypatch.setattr("clipforge.manager.scheduler.run_encode", _fake_encode)
    monkeypatch.setattr(
        "clipforge.manager.scheduler.verify_clip",
        lambda **kw: ClipVerification(
            valid=True,
            path=kw["clip_path"],
            size_bytes=900,
            is_oversize=False,
            format_name="matroska,webm",
            video_codec="vp9",
            audio_codec=None,
            duration_seconds=10.0,
            errors=[],
        ),
    )
    monkeypatch.setattr(
        "clipforge.manager.scheduler.check_quality_gate",
        lambda **_kw: QualityVerdict(
            passed=True, metric="none", score=None, threshold=None, sampled=False
        ),
    )

    res = run_job(plan=plan, probe=probe, config=cfg, output_dir=out_dir, db_path=db_path)

    assert res.state == JobState.COMPLETED
    assert res.clip_results[0].state == ClipState.COMPLETED
    assert thermal_calls == [85]
    assert len(seen_cmds) == 2
    assert "vp9_vaapi" in seen_cmds[0]
    assert "libvpx-vp9" in seen_cmds[1]
    assert seen_cmds[1][seen_cmds[1].index("-threads") + 1] == "2"
    assert seen_cmds[1][seen_cmds[1].index("-lag-in-frames") + 1] == "8"


def test_split_cli_rejects_invalid_hw_accel_FR_ENC_08(tmp_path: Path) -> None:
    """Passing an invalid --hw-accel value fails cleanly with usage exit code 2."""
    dummy = tmp_path / "v.mp4"
    dummy.write_bytes(b"x")
    runner = CliRunner()
    result = runner.invoke(app, ["split", str(dummy), "--hw-accel", "cuda"])
    assert result.exit_code == 2
