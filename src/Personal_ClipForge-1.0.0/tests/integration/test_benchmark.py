"""Integration tests for benchmark command and Phase 13 hardware path (FR-BEN-02, FR-ENC-08)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from clipforge.cli.main import app


def test_benchmark_cli_json_and_recommendation_FR_BEN_02(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Real benchmark run measures fast/balanced across threads and returns recommendation."""
    state_dir = tmp_path / "state"
    monkeypatch.setenv("XDG_STATE_HOME", str(state_dir))

    runner = CliRunner()
    result = runner.invoke(
        app,
        [
            "benchmark",
            "--duration",
            "1.0",
            "--profiles",
            "fast,balanced",
            "--threads",
            "1,2",
            "--json",
        ],
    )
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)

    assert data["context"]["backend"] == "libvpx-vp9"
    assert data["context"]["hw_accel"] == "off"
    assert len(data["results"]) == 4
    assert all(r["success"] is True for r in data["results"])
    assert all(r["size_bytes"] > 0 for r in data["results"])
    assert all(r["elapsed_seconds"] > 0 for r in data["results"])
    assert data["recommendation"]["profile"] in ("fast", "balanced", "best")
    assert data["recommendation"]["ffmpeg_threads"] in (1, 2)

    # Working scratch directory under XDG_STATE_HOME is cleaned up after benchmark.
    bench_root = state_dir / "clipforge" / "benchmark"
    assert not bench_root.exists() or not any(bench_root.iterdir())


def test_benchmark_cli_invalid_options_FR_BEN_02() -> None:
    """Invalid benchmark flags fail with UsageError exit code 2."""
    runner = CliRunner()

    r1 = runner.invoke(app, ["benchmark", "--duration", "0.2"])
    assert r1.exit_code == 2

    r2 = runner.invoke(app, ["benchmark", "--profiles", "ultra"])
    assert r2.exit_code == 2

    r3 = runner.invoke(app, ["benchmark", "--threads", "0"])
    assert r3.exit_code == 2

    r4 = runner.invoke(app, ["benchmark", "--hw-accel", "nvenc"])
    assert r4.exit_code == 2


def test_split_with_hw_accel_auto_real_clip_FR_ENC_08(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """split --hw-accel auto completes cleanly (using VAAPI or falling back to software)."""
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))

    src = tmp_path / "sample.mp4"
    gen = subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-nostdin",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=640x360:rate=30:duration=2",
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
            str(src),
        ],
        capture_output=True,
        text=True,
        check=False,
        shell=False,
    )
    assert gen.returncode == 0, gen.stderr

    out_dir = tmp_path / "out"
    runner = CliRunner()
    res = runner.invoke(
        app,
        [
            "split",
            str(src),
            "--output",
            str(out_dir),
            "--hw-accel",
            "auto",
            "--quality-metric",
            "none",
            "--no-dashboard",
            "--json",
        ],
    )
    assert res.exit_code == 0, res.output
    payload = json.loads(res.stdout)
    assert payload["state"] == "COMPLETED"
    assert payload["completed_clips"] == 1
    assert (out_dir / "clip_0001.webm").is_file()
