"""Quality comparison must tolerate container timestamp precision."""

import shutil
import subprocess
from pathlib import Path

import pytest

from clipforge.optimizer.quality import measure_quality


def test_ssim_matches_frames_across_container_timebases(tmp_path: Path) -> None:
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg required")
    source = tmp_path / "source.nut"
    rounded = tmp_path / "rounded.mkv"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=160x90:rate=24:duration=2",
            "-c:v",
            "ffv1",
            str(source),
        ],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-i",
            str(source),
            "-c:v",
            "copy",
            str(rounded),
        ],
        check=True,
        capture_output=True,
    )
    assert measure_quality(rounded, source, 0, 2_000_000) > 0.9999
