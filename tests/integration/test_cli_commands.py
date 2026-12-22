"""Integration tests for status, report, config, clean, and config.yaml precedence."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from rich.text import Text
from typer.testing import CliRunner

from clipforge.cli.main import app
from clipforge.core.constants import ClipState, ExitCode, JobState
from clipforge.reporting.report import build_job_report
from clipforge.storage.manifest import read_manifest

runner = CliRunner()


def test_report_export_redacts_and_replaces_atomically(tmp_path: Path) -> None:
    report = build_job_report(
        job_id=1,
        input_path=tmp_path / "personal-video.mp4",
        output_dir=tmp_path,
        state=JobState.FAILED,
        total_clips=1,
        completed_clips=0,
        failed_clips=1,
        review_clips=0,
        elapsed_seconds=1.0,
        clips=[{"index": 1, "state": ClipState.FAILED.value, "error": "private diagnostic"}],
    )
    report.pop("schema_version")  # A legacy report is still displayable.
    report["recovery_command"] = "untrusted suggested command"
    report_path = tmp_path / "report.json"
    report_path.write_text(json.dumps(report), encoding="utf-8")
    output = tmp_path / "share.json"
    output.write_text("old export", encoding="utf-8")
    unrelated = tmp_path / "keep.txt"
    unrelated.write_text("keep", encoding="utf-8")
    (tmp_path / ".share.json.tmp").symlink_to(unrelated)

    imported = runner.invoke(app, ["report", "--output", str(tmp_path), "--json"])
    assert imported.exit_code == ExitCode.SUCCESS.value, imported.output
    assert json.loads(imported.output)["recovery_command"] is None

    arguments = ["report", "--output", str(tmp_path), "--redact", "--export", str(output), "--json"]
    refused = runner.invoke(app, arguments)
    assert refused.exit_code == ExitCode.USAGE.value
    assert output.read_text(encoding="utf-8") == "old export"
    refused = runner.invoke(app, [*arguments, "--replace-export"])
    assert refused.exit_code == ExitCode.USAGE.value
    assert output.read_text(encoding="utf-8") == "old export"
    output.write_text(report_path.read_text(encoding="utf-8"), encoding="utf-8")

    result = runner.invoke(
        app,
        [*arguments, "--replace-export"],
    )
    assert result.exit_code == ExitCode.SUCCESS.value, result.output
    exported = output.read_text(encoding="utf-8")
    assert json.loads(exported) == json.loads(result.output)
    assert json.loads(exported)["failed_clips"] == 1
    for private in (str(tmp_path), "personal-video", "private diagnostic", "untrusted suggested"):
        assert private not in exported
    assert unrelated.read_text(encoding="utf-8") == "keep"

    report["failures"][0]["index"] = "1"
    report_path.write_text(json.dumps(report), encoding="utf-8")
    invalid = runner.invoke(app, ["report", "--output", str(tmp_path), "--json"])
    assert invalid.exit_code == ExitCode.USAGE.value
    assert "invalid job metadata" in invalid.output


def test_clean_requires_explicit_job_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    unrelated = tmp_path / "download.part"
    unrelated.write_bytes(b"keep")

    for args in (["clean", "--yes"], ["clean", str(tmp_path), "--yes"]):
        result = runner.invoke(app, args)
        assert result.exit_code == ExitCode.USAGE.value, result.output
        assert unrelated.read_bytes() == b"keep"
        assert not (tmp_path / ".clipforge.lock").exists()


def _make_sample_mp4(path: Path, duration: float = 6.0) -> None:
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-nostdin",
            "-f",
            "lavfi",
            "-i",
            f"testsrc2=size=320x240:rate=24:duration={duration}",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency=440:sample_rate=48000:duration={duration}",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "64k",
            str(path),
        ],
        check=True,
        capture_output=True,
    )


def test_config_command_and_yaml_precedence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    xdg_cfg = tmp_path / "xdg_config"
    xdg_data = tmp_path / "xdg_data"
    xdg_state = tmp_path / "xdg_state"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg_cfg))
    monkeypatch.setenv("XDG_DATA_HOME", str(xdg_data))
    monkeypatch.setenv("XDG_STATE_HOME", str(xdg_state))

    cfg_dir = xdg_cfg / "clipforge"
    cfg_dir.mkdir(parents=True)
    cfg_file = cfg_dir / "config.yaml"
    cfg_file.write_text(
        f"processing:\n  clip_duration_seconds: 3.0\n"
        f"output:\n  profile: fast\n"
        f"quality:\n  metric: none\n"
        f"paths:\n  database: {xdg_data}/clipforge/jobs.db\n  logs: {xdg_state}/clipforge/logs\n",
        encoding="utf-8",
    )

    path_res = runner.invoke(app, ["config", "--path"])
    assert path_res.exit_code == 0
    assert str(cfg_file) in path_res.output

    json_res = runner.invoke(app, ["config", "--json"])
    assert json_res.exit_code == 0
    parsed = json.loads(json_res.output)
    assert parsed["processing"]["clip_duration_seconds"] == 3.0
    assert parsed["output"]["profile"] == "fast"
    assert parsed["quality"]["metric"] == "none"

    bad_cfg = tmp_path / "bad.yaml"
    bad_cfg.write_text("output:\n  nonexistent_key: true\n", encoding="utf-8")
    bad_res = runner.invoke(app, ["config", "--file", str(bad_cfg)])
    assert bad_res.exit_code == ExitCode.USAGE.value
    assert "nonexistent_key" in bad_res.output

    # Verify split honors config.yaml (duration 3.0 -> 2 clips on 6s video) without --duration
    video = tmp_path / "sample.mp4"
    _make_sample_mp4(video, duration=6.0)
    out_dir = tmp_path / "out"

    dry_res = runner.invoke(
        app,
        ["split", str(video), "--output", str(out_dir), "--dry-run", "--json"],
    )
    assert dry_res.exit_code == 0
    plan_json = json.loads(dry_res.output)
    assert plan_json["clip_count"] == 2

    # CLI flag overrides config.yaml
    dry_cli = runner.invoke(
        app,
        ["split", str(video), "--output", str(out_dir), "--duration", "2", "--dry-run", "--json"],
    )
    assert dry_cli.exit_code == 0
    assert json.loads(dry_cli.output)["clip_count"] == 3


def test_split_status_report_clean_and_verify_e2e(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    xdg_cfg = tmp_path / "xdg_config"
    xdg_data = tmp_path / "xdg_data"
    xdg_state = tmp_path / "xdg_state"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg_cfg))
    monkeypatch.setenv("XDG_DATA_HOME", str(xdg_data))
    monkeypatch.setenv("XDG_STATE_HOME", str(xdg_state))

    video = tmp_path / "sample.mp4"
    _make_sample_mp4(video, duration=4.0)
    out_dir = tmp_path / "clips_out"

    res = runner.invoke(
        app,
        [
            "split",
            str(video),
            "--output",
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
    assert res.exit_code == 0, res.output
    assert (out_dir / "clip_0001.webm").is_file()
    assert (out_dir / "clip_0002.webm").is_file()
    manifest = read_manifest(out_dir)
    assert manifest is not None
    assert manifest["completed_clips"] == 2

    # status command (table + json)
    st = runner.invoke(app, ["status", str(video), "--output", str(out_dir), "--json"])
    assert st.exit_code == 0, st.output
    st_data = json.loads(st.output)
    assert st_data["job"]["completed_clips"] == 2
    assert len(st_data["clips"]) == 2

    st_all = runner.invoke(app, ["status", "--json"])
    assert st_all.exit_code == 0
    assert len(json.loads(st_all.output)["jobs"]) == 1

    # report command (json + export)
    exported = tmp_path / "exported_report.json"
    rp = runner.invoke(
        app,
        ["report", str(video), "--output", str(out_dir), "--export", str(exported), "--json"],
    )
    assert rp.exit_code == 0, rp.output
    rp_data = json.loads(rp.output)
    assert rp_data["expected_clips"] == 2
    assert rp_data["completed_clips"] == 2
    assert exported.is_file()
    assert json.loads(exported.read_text(encoding="utf-8")) == rp_data
    cached = out_dir / "report.json"
    cached.write_text(json.dumps({**rp_data, "recovery_command": "untrusted"}), encoding="utf-8")
    regenerated = runner.invoke(app, ["report", str(video), "--output", str(out_dir), "--json"])
    assert regenerated.exit_code == ExitCode.SUCCESS.value
    assert json.loads(regenerated.output)["recovery_command"] is None

    # clean command: plants orphan .part & passlog, verifies dry-run + actual clean keep real clips
    tmp_sub = out_dir / ".clipforge_tmp"
    tmp_sub.mkdir(exist_ok=True)
    orphan_part = tmp_sub / "clip_0001.webm.part"
    orphan_log = tmp_sub / "clip_0001.webm_passlog-0.log"
    unrelated = out_dir / "download.part"
    unexpected = tmp_sub / "clip_0099.webm.part"
    ready = tmp_sub / "clip_0001.webm.ready"
    symlink = tmp_sub / "clip_0002.webm.part"
    orphan_part.write_bytes(b"orphan")
    orphan_log.write_bytes(b"passlog")
    for path in (unrelated, unexpected, ready):
        path.write_bytes(b"keep")
    symlink.symlink_to(unrelated)

    cl_dry = runner.invoke(app, ["clean", str(out_dir)])
    assert cl_dry.exit_code == 0
    assert "Dry run" in cl_dry.output
    assert orphan_part.is_file()

    cl = runner.invoke(app, ["clean", str(out_dir), "--yes"])
    assert cl.exit_code == 0
    assert not orphan_part.exists()
    assert not orphan_log.exists()
    assert all(path.is_file() for path in (unrelated, unexpected, ready))
    assert symlink.is_symlink()
    assert (out_dir / "clip_0001.webm").is_file()
    assert (out_dir / "manifest.json").is_file()
    assert (out_dir / "report.json").is_file()

    # verify command agrees with disk
    vf = runner.invoke(app, ["verify", str(video), "--output", str(out_dir)])
    assert vf.exit_code == 0, vf.output

    # duplicate split on same input + output refuses cleanly (exit 2, RULE-19)
    dup = runner.invoke(app, ["split", str(video), "-o", str(out_dir), "--no-dashboard"])
    assert dup.exit_code == 2
    assert "fix:" in dup.output

    ready.unlink()
    resume_args = ["resume", str(video), "--output", str(out_dir)]
    intact = runner.invoke(app, resume_args)
    assert intact.exit_code == ExitCode.SUCCESS.value, intact.output
    clip = out_dir / "clip_0001.webm"
    content = clip.read_bytes()
    clip.write_bytes(bytes([content[0] ^ 1]) + content[1:])
    corrupted = runner.invoke(app, resume_args)
    assert corrupted.exit_code == ExitCode.COMPLETED_WITH_ISSUES.value, corrupted.output
    assert "stored SHA-256" in Text.from_ansi(corrupted.output).plain
