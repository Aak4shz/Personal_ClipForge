"""Integration tests for the batch command (Phase 12, FR-INP-01/02, RULE-74)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

import pytest
from rich.text import Text
from typer.testing import CliRunner

from clipforge.cli.exit_codes import ExitCode
from clipforge.cli.main import app
from clipforge.core.constants import JobState
from clipforge.core.errors import UsageError
from clipforge.manager.scheduler import JobResult
from clipforge.probe.ffprobe import FFprobeResult

runner = CliRunner()


def _probe_result() -> FFprobeResult:
    return FFprobeResult(
        streams=[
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
        format={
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
    )


def _install_fakes(monkeypatch: pytest.MonkeyPatch, bad_names: set[str] | None = None) -> None:
    bad = bad_names or set()

    def fake_probe(path: Path) -> FFprobeResult:
        if path.name in bad:
            raise UsageError(
                what=f"cannot probe {path.name}",
                meaning="the file is not a readable video",
                fix="replace the file or remove it from the batch",
            )
        return _probe_result()

    def fake_run_job(**kwargs: Any) -> JobResult:
        output_dir = cast(Path, kwargs["output_dir"])
        output_dir.mkdir(parents=True, exist_ok=True)
        (output_dir / "clip_0001.webm").write_bytes(b"\x1a\x45\xdf\xa3")
        plan = kwargs["plan"]
        total = cast(int, plan.clip_count)
        return JobResult(
            input_path=cast(Path, plan.input_path),
            output_dir=output_dir,
            state=JobState.COMPLETED,
            clip_results=[],
            total_clips=total,
            completed_clips=total,
            failed_clips=0,
            review_clips=0,
        )

    monkeypatch.setattr("clipforge.cli.commands.batch.run_ffprobe", fake_probe)
    monkeypatch.setattr("clipforge.cli.commands.batch.run_job", fake_run_job)


def test_separate_batches_with_same_stem_keep_prior_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_fakes(monkeypatch)
    first = _touch(tmp_path / "a" / "same.mp4")
    second = _touch(tmp_path / "b" / "same.mp4")
    root = tmp_path / "out"
    for input_file in (first, second):
        result = runner.invoke(app, ["batch", str(input_file), "--yes", "--output", str(root)])
        assert result.exit_code == ExitCode.SUCCESS.value, result.output
    assert (root / "same" / "clip_0001.webm").is_file()
    assert (root / "same_2" / "clip_0001.webm").is_file()


@pytest.fixture(autouse=True)
def _isolated_data_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))


def _touch(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"not really a video")
    return path


def test_batch_two_good_one_bad_keeps_outputs_separate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_fakes(monkeypatch, bad_names={"bad.mp4"})
    good1 = _touch(tmp_path / "one" / "good1.mp4")
    bad = _touch(tmp_path / "two" / "bad.mp4")
    good2 = _touch(tmp_path / "three" / "good2.mp4")
    root = tmp_path / "out"

    result = runner.invoke(
        app,
        ["batch", str(good1), str(bad), str(good2), "--yes", "--output", str(root)],
    )

    assert result.exit_code == ExitCode.COMPLETED_WITH_ISSUES.value, result.stdout
    assert (root / "good1" / "clip_0001.webm").is_file()
    assert (root / "good2" / "clip_0001.webm").is_file()
    assert not (root / "bad").exists()
    assert "cannot probe bad.mp4" in result.stdout


@pytest.mark.parametrize("json_progress", [False, True])
@pytest.mark.parametrize("has_success", [False, True])
def test_batch_counts_input_rejections(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, json_progress: bool, has_success: bool
) -> None:
    _install_fakes(monkeypatch, bad_names={"bad.mp4"})
    args = ["batch", str(tmp_path / "missing.mp4"), "--yes", "--output", str(tmp_path / "out")]
    if has_success:
        args.extend([str(_touch(tmp_path / "good.mp4")), str(_touch(tmp_path / "bad.mp4"))])
    if json_progress:
        args.append("--json-progress")
    result = runner.invoke(app, args)
    expected = ExitCode.COMPLETED_WITH_ISSUES if has_success else ExitCode.FATAL
    issues = 2 if has_success else 1
    assert result.exit_code == expected.value, result.stdout
    if json_progress:
        summary = json.loads(result.stdout.splitlines()[-1])
        assert summary["event"] == "batch_end"
        assert summary["completed_jobs"] == int(has_success)
        assert summary["issues"] == len(summary["rejected"]) == issues
    else:
        assert "missing.mp4" in result.stdout
        assert f"{int(has_success)} completed, {issues} issue(s)." in Text.from_ansi(
            result.stdout
        ).plain


def test_batch_same_stem_gets_distinct_folders(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_fakes(monkeypatch)
    first = _touch(tmp_path / "a" / "same.mp4")
    second = _touch(tmp_path / "b" / "same.mp4")
    root = tmp_path / "out"

    result = runner.invoke(app, ["batch", str(first), str(second), "--yes", "--output", str(root)])

    assert result.exit_code == ExitCode.SUCCESS.value, result.stdout
    assert (root / "same" / "clip_0001.webm").is_file()
    assert (root / "same_2" / "clip_0001.webm").is_file()


def test_batch_uses_configured_duration_and_tail_policy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_fakes(monkeypatch)
    probe = _probe_result()
    probe.format["duration"] = "2.5"
    monkeypatch.setattr("clipforge.cli.commands.batch.run_ffprobe", lambda _: probe)
    config_home = tmp_path / "config"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config_home))
    config_file = config_home / "clipforge" / "config.yaml"
    config_file.parent.mkdir(parents=True)
    config_file.write_text(
        "processing:\n  clip_duration_seconds: 2.0\n  tail_policy: keep\n", encoding="utf-8"
    )
    video = _touch(tmp_path / "movie.mp4")
    result = runner.invoke(app, ["batch", str(video), "--yes", "--output", str(tmp_path / "out")])
    assert result.exit_code == ExitCode.SUCCESS.value, result.output
    assert "2/2" in result.output


def test_batch_recursive_folder_scan(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _install_fakes(monkeypatch)
    _touch(tmp_path / "in" / "top.mp4")
    _touch(tmp_path / "in" / "nested" / "deep.mkv")
    root = tmp_path / "out"

    result = runner.invoke(
        app,
        ["batch", str(tmp_path / "in"), "--recursive", "--yes", "--output", str(root)],
    )

    assert result.exit_code == ExitCode.SUCCESS.value, result.stdout
    assert (root / "top" / "clip_0001.webm").is_file()
    assert (root / "deep" / "clip_0001.webm").is_file()


def test_batch_requires_yes_when_stdin_is_not_a_tty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_fakes(monkeypatch)
    video = _touch(tmp_path / "video.mp4")

    result = runner.invoke(app, ["batch", str(video)])

    assert result.exit_code == ExitCode.USAGE.value
    assert "--yes" in result.output
