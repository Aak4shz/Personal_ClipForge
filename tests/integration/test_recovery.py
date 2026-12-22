"""Integration tests for Phase 11 recovery commands (FR-REP-01 to FR-REP-07, FR-INP-06).

Covers retry (--failed, --needs-review), reprocess (--clip N / --clips A-B, --force),
verify (--deep, --rebuild), cancel (PAUSED/INTERRUPTED -> CANCELLED), and probe --deep-scan.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any, cast

import pytest
from typer.testing import CliRunner

from clipforge.cli.exit_codes import ExitCode
from clipforge.cli.main import app
from clipforge.core.config import (
    ClipForgeConfig,
    FaultToleranceConfig,
    OptimizerConfig,
)
from clipforge.core.constants import ClipState, JobState
from clipforge.encoding.runner import EncodeResult
from clipforge.encoding.verify import ClipVerification
from clipforge.manager.locks import JobLock
from clipforge.optimizer.quality import QualityVerdict
from clipforge.storage.db import _connect
from clipforge.storage.manifest import write_manifest
from clipforge.storage.repo import (
    append_attempt,
    create_job,
    insert_clip,
    load_job,
    load_job_clips,
    set_job_counts,
    set_job_state,
    update_clip_state,
)
from clipforge.storage.schema import init_schema
from clipforge.utils.hashing import fingerprint

runner = CliRunner()


@pytest.fixture(autouse=True)
def _set_xdg_data_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Point XDG_DATA_HOME at tmp_path so CLI load_config() uses the tmp database."""
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))


def _has_ffmpeg_and_ffprobe() -> bool:
    try:
        subprocess.run(["ffprobe", "-version"], capture_output=True, check=True)
        subprocess.run(["ffmpeg", "-version"], capture_output=True, check=True)
        return True
    except (FileNotFoundError, subprocess.CalledProcessError):
        return False


def _make_probe(tmp_path: Path) -> tuple[Path, Any]:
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
    probe_result = type(
        "FFprobeResult",
        (),
        {"streams": raw["streams"], "format": raw["format"]},
    )()
    from clipforge.probe.metadata import normalize

    probe = normalize(probe_result, input_file)
    return input_file, probe


def _make_config(tmp_path: Path) -> ClipForgeConfig:
    config = ClipForgeConfig(
        optimizer=OptimizerConfig(
            crf_start=32,
            crf_max=51,
            max_total_encodes=4,
            size_attempts=2,
            two_pass_fallback=True,
        ),
        fault_tolerance=FaultToleranceConfig(
            fault_retries=1, retry_delays_seconds=[0.01], timeout_factor=2.0
        ),
    )
    config.paths.database = tmp_path / "clipforge" / "clipforge.db"
    return config


def _make_job(tmp_path: Path, states: dict[int, str] | None = None) -> tuple[Path, Path, int, Any]:
    """Create a job with 3 clips in the given states; returns (input, out_dir, job_id, probe)."""
    db_path = tmp_path / "clipforge" / "clipforge.db"
    out_dir = tmp_path / "out"
    out_dir.mkdir(parents=True)
    with _connect(db_path) as conn:
        init_schema(conn)

    input_file, probe = _make_probe(tmp_path)
    states = states or {
        1: ClipState.COMPLETED.value,
        2: ClipState.FAILED.value,
        3: ClipState.FAILED.value,
    }
    job_id = create_job(db_path, input_file, out_dir, {"processing": {}, "output": {}})
    for idx in (1, 2, 3):
        insert_clip(db_path, job_id, idx, (idx - 1) * 10_000_000, 10_000_000)
        state = states[idx]
        if state == ClipState.COMPLETED.value:
            p = out_dir / f"clip_{idx:04d}.webm"
            p.write_bytes(b"\x1a\x45\xdf\xa3" + b"\x00" * 100)
            update_clip_state(
                db_path,
                job_id,
                idx,
                ClipState.COMPLETED,
                output_path=p,
                size_bytes=len(p.read_bytes()),
                total_encodes=1,
            )
            append_attempt(
                db_path,
                job_id,
                idx,
                1,
                "encode",
                "success",
                size_bytes=len(p.read_bytes()),
            )
        else:
            update_clip_state(db_path, job_id, idx, ClipState(state))
    comp_count = sum(1 for s in states.values() if s == ClipState.COMPLETED.value)
    set_job_counts(db_path, job_id, 3, comp_count, 0, 0)
    return input_file, out_dir, job_id, probe


def _run_cli(args: list[str], out_dir: Path | None = None) -> Any:
    full_args = [*args, "--output", str(out_dir)] if out_dir is not None else args
    return runner.invoke(app, full_args)


def _write_valid_clip(path: Path) -> None:
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=160x90:duration=1",
            "-c:v",
            "libvpx-vp9",
            "-threads",
            "1",
            str(path),
        ],
        check=True,
        capture_output=True,
    )


def _fake_encode(monkeypatch: pytest.MonkeyPatch, size_bytes: int = 1000) -> None:
    """Patch run_encode so every encode writes a valid dummy clip and succeeds."""

    def fake_run_encode(*args: Any, **kwargs: Any) -> EncodeResult:
        out_path = kwargs.get("output_part_path")
        if out_path is not None:
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_bytes(b"\x1a\x45\xdf\xa3" + b"\x00" * size_bytes)
        return EncodeResult(
            output_path=out_path or Path("x.part"),
            exit_code=0,
            success=True,
            size_bytes=size_bytes,
            duration_seconds=10.0,
            stderr_tail="",
            is_timeout=False,
        )

    monkeypatch.setattr("clipforge.manager.scheduler.run_encode", fake_run_encode)


def _fake_verify_valid(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_verify(clip_path: Path | str, **kwargs: Any) -> ClipVerification:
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

    monkeypatch.setattr("clipforge.encoding.verify.verify_clip", fake_verify)
    monkeypatch.setattr("clipforge.manager.scheduler.verify_clip", fake_verify)

    def fake_quality(*args: Any, **kwargs: Any) -> QualityVerdict:
        return QualityVerdict(
            passed=True,
            metric="ssim",
            score=0.99,
            threshold=0.95,
            sampled=True,
            error=None,
        )

    monkeypatch.setattr("clipforge.manager.scheduler.check_quality_gate", fake_quality)


def _fake_probe_module(monkeypatch: pytest.MonkeyPatch, probe: Any) -> None:
    """Mock ffprobe run and normalization so CLI commands don't hit real ffprobe."""
    monkeypatch.setattr("clipforge.cli.commands.retry.run_ffprobe", lambda p: None)
    monkeypatch.setattr("clipforge.cli.commands.retry.normalize", lambda r, p: probe)
    monkeypatch.setattr("clipforge.cli.commands.reprocess.run_ffprobe", lambda p: None)
    monkeypatch.setattr("clipforge.cli.commands.reprocess.normalize", lambda r, p: probe)
    monkeypatch.setattr("clipforge.cli.commands.probe.run_ffprobe", lambda p: None)
    monkeypatch.setattr("clipforge.cli.commands.probe.normalize", lambda r, p: probe)


# ---------------------------------------------------------------- retry


@pytest.mark.skipif(not _has_ffmpeg_and_ffprobe(), reason="ffmpeg/ffprobe not available")
def test_retry_failed_resets_and_requeues(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """retry --failed resets FAILED clips to PENDING and re-runs them (FR-REP-01)."""
    input_file, out_dir, job_id, probe = _make_job(
        tmp_path,
        {
            1: ClipState.COMPLETED.value,
            2: ClipState.FAILED_SIZE.value,
            3: ClipState.FAILED_LIMIT.value,
        },
    )
    db_path = tmp_path / "clipforge" / "clipforge.db"
    set_job_state(db_path, job_id, JobState.COMPLETED_WITH_ISSUES)
    _fake_encode(monkeypatch)
    _fake_verify_valid(monkeypatch)
    _fake_probe_module(monkeypatch, probe)

    result = _run_cli(["retry", str(input_file), "--failed"], out_dir)
    assert result.exit_code == ExitCode.SUCCESS.value, result.stdout

    clips = load_job_clips(tmp_path / "clipforge" / "clipforge.db", job_id)
    states = {c["index"]: c["state"] for c in clips}
    assert states[1] == ClipState.COMPLETED.value
    assert states[2] == ClipState.COMPLETED.value
    assert states[3] == ClipState.COMPLETED.value


@pytest.mark.skipif(not _has_ffmpeg_and_ffprobe(), reason="ffmpeg/ffprobe not available")
def test_retry_needs_review_with_profile(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """retry --needs-review --profile best re-runs review clips (FR-REP-02)."""
    input_file, out_dir, job_id, probe = _make_job(
        tmp_path,
        {1: ClipState.COMPLETED.value, 2: ClipState.NEEDS_REVIEW.value, 3: ClipState.FAILED.value},
    )
    _fake_encode(monkeypatch)
    _fake_verify_valid(monkeypatch)
    _fake_probe_module(monkeypatch, probe)

    result = _run_cli(["retry", str(input_file), "--needs-review", "--profile", "best"], out_dir)
    assert result.exit_code == ExitCode.COMPLETED_WITH_ISSUES.value, result.stdout

    clips = load_job_clips(tmp_path / "clipforge" / "clipforge.db", job_id)
    states = {c["index"]: c["state"] for c in clips}
    assert states[2] == ClipState.COMPLETED.value


def test_retry_nothing_to_retry(tmp_path: Path) -> None:
    """retry with no failed/review clips reports nothing to retry and exits 0."""
    input_file, out_dir, _job_id, _probe = _make_job(
        tmp_path,
        {1: ClipState.COMPLETED.value, 2: ClipState.COMPLETED.value, 3: ClipState.COMPLETED.value},
    )
    result = _run_cli(["retry", str(input_file), "--failed"], out_dir)
    assert result.exit_code == ExitCode.SUCCESS.value, result.stdout
    assert "Nothing to retry" in result.stdout


def test_retry_terminal_job_already_done(tmp_path: Path) -> None:
    """retry on a COMPLETED job reports already done and exits 0."""
    input_file, out_dir, job_id, _probe = _make_job(
        tmp_path,
        {1: ClipState.COMPLETED.value, 2: ClipState.COMPLETED.value, 3: ClipState.COMPLETED.value},
    )
    set_job_state(tmp_path / "clipforge" / "clipforge.db", job_id, JobState.COMPLETED)
    result = _run_cli(["retry", str(input_file), "--failed"], out_dir)
    assert result.exit_code == ExitCode.SUCCESS.value, result.stdout
    assert "Already" in result.stdout


def test_retry_fingerprint_refusal(tmp_path: Path) -> None:
    """retry refuses a modified input via fingerprint (FR-RES-06 / RULE-26)."""
    input_file, out_dir, job_id, _probe = _make_job(
        tmp_path,
        {1: ClipState.FAILED.value, 2: ClipState.FAILED.value, 3: ClipState.FAILED.value},
    )
    set_job_state(tmp_path / "clipforge" / "clipforge.db", job_id, JobState.PROCESSING)

    stored_fp = fingerprint(input_file)
    with open(input_file, "ab") as f:
        f.write(b"x")

    with _connect(tmp_path / "clipforge" / "clipforge.db") as conn:
        conn.execute(
            "UPDATE jobs SET config_snapshot = ? WHERE id = ?",
            (json.dumps({"input_fingerprint": stored_fp["sha256"]}), job_id),
        )

    result = _run_cli(["retry", str(input_file), "--failed"], out_dir)
    assert result.exit_code == ExitCode.USAGE.value, result.output
    assert "fingerprint" in result.output.lower() or "changed" in result.output.lower()


# ---------------------------------------------------------------- reprocess


@pytest.mark.skipif(not _has_ffmpeg_and_ffprobe(), reason="ffmpeg/ffprobe not available")
def test_reprocess_clip_force_completed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """reprocess --clip N --force re-encodes a completed clip (FR-REP-03, RULE-66)."""
    input_file, out_dir, job_id, probe = _make_job(
        tmp_path,
        {1: ClipState.COMPLETED.value, 2: ClipState.COMPLETED.value, 3: ClipState.COMPLETED.value},
    )
    _fake_encode(monkeypatch, size_bytes=2000)
    _fake_verify_valid(monkeypatch)
    _fake_probe_module(monkeypatch, probe)

    # Without --force: completed clip is skipped.
    result = _run_cli(["reprocess", str(input_file), "--clip", "1"], out_dir)
    assert result.exit_code == ExitCode.SUCCESS.value, result.stdout
    assert "skip" in result.stdout

    # With --force: clip 1 is reprocessed and attempt history appended.
    legacy_bytes = (out_dir / "clip_0001.webm").read_bytes()
    result = _run_cli(["reprocess", str(input_file), "--clip", "1", "--force"], out_dir)
    assert result.exit_code == ExitCode.SUCCESS.value, result.stdout
    (backup,) = out_dir.glob(".clipforge-quarantine-*/clip_0001.webm")
    assert backup.read_bytes() == legacy_bytes

    db_path = tmp_path / "clipforge" / "clipforge.db"
    clips = load_job_clips(db_path, job_id)
    assert cast(int, clips[0]["size_bytes"]) >= 2000
    with _connect(db_path) as conn:
        rows = conn.execute(
            "SELECT type, result FROM attempts WHERE job_id = ? AND clip_index = 1 "
            "ORDER BY attempt_number",
            (job_id,),
        ).fetchall()
    kinds = [r[0] for r in rows]
    assert "encode" in kinds and "reprocess" in kinds


@pytest.mark.skipif(not _has_ffmpeg_and_ffprobe(), reason="ffmpeg/ffprobe not available")
def test_reprocess_range_clips(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """reprocess --clips A-B re-encodes a range of pending/failed clips (FR-REP-04)."""
    input_file, out_dir, job_id, probe = _make_job(
        tmp_path,
        {1: ClipState.PENDING.value, 2: ClipState.FAILED.value, 3: ClipState.FAILED.value},
    )
    _fake_encode(monkeypatch)
    _fake_verify_valid(monkeypatch)
    _fake_probe_module(monkeypatch, probe)

    result = _run_cli(["reprocess", str(input_file), "--clips", "1-3"], out_dir)
    assert result.exit_code == ExitCode.SUCCESS.value, result.stdout

    clips = load_job_clips(tmp_path / "clipforge" / "clipforge.db", job_id)
    states = {c["index"]: c["state"] for c in clips}
    assert states[1] == ClipState.COMPLETED.value
    assert states[2] == ClipState.COMPLETED.value
    assert states[3] == ClipState.COMPLETED.value


# ---------------------------------------------------------------- verify


def test_verify_agrees_with_disk(tmp_path: Path) -> None:
    """verify reports agreement across manifest, database, and disk (FR-REP-05)."""
    input_file, out_dir, job_id, _probe = _make_job(
        tmp_path,
        {1: ClipState.COMPLETED.value, 2: ClipState.COMPLETED.value, 3: ClipState.FAILED.value},
    )

    write_manifest(
        out_dir,
        job_id,
        [
            {"index": 1, "state": "COMPLETED", "path": str(out_dir / "clip_0001.webm")},
            {"index": 2, "state": "COMPLETED", "path": str(out_dir / "clip_0002.webm")},
            {"index": 3, "state": "FAILED", "path": None},
        ],
    )

    result = _run_cli(["verify", str(input_file)], out_dir)
    assert result.exit_code == ExitCode.SUCCESS.value, result.stdout
    assert "Verify OK" in result.stdout

    quarantine = out_dir / ".clipforge-quarantine-test"
    quarantine.mkdir()
    (quarantine / "clip_0003.webm").write_bytes(b"quarantined")
    result = _run_cli(["verify", str(input_file)], out_dir)
    assert result.exit_code == ExitCode.SUCCESS.value, result.stdout

    for name in ("clip_0003.webm", "clip_01.webm"):
        unexpected = out_dir / name
        unexpected.write_bytes(b"unexpected")
        result = _run_cli(["verify", str(input_file)], out_dir)
        assert result.exit_code == ExitCode.COMPLETED_WITH_ISSUES.value, result.stdout
        assert "unexpected" in result.stdout
        unexpected.unlink()


def test_verify_deep_reports_mismatch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """verify --deep runs decode pass and flags invalid clips (FR-REP-06)."""
    input_file, out_dir, _job_id, _probe = _make_job(
        tmp_path,
        {1: ClipState.COMPLETED.value, 2: ClipState.COMPLETED.value, 3: ClipState.FAILED.value},
    )

    def fake_verify(clip_path: Path | str, **kwargs: Any) -> ClipVerification:
        path = Path(str(clip_path))
        if path.name == "clip_0001.webm":
            return ClipVerification(
                path=path,
                valid=False,
                size_bytes=1000,
                is_oversize=False,
                format_name="webm",
                video_codec="libvpx-vp9",
                audio_codec="libopus",
                duration_seconds=10.0,
                errors=["bad frames"],
                timing_mismatch=False,
            )
        return ClipVerification(
            path=path,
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

    monkeypatch.setattr("clipforge.encoding.verify.verify_clip", fake_verify)

    result = _run_cli(["verify", str(input_file), "--deep"], out_dir)
    assert result.exit_code == ExitCode.COMPLETED_WITH_ISSUES.value, result.stdout
    assert "MISMATCH" in result.stdout or "mismatch" in result.stdout.lower()


@pytest.mark.skipif(not _has_ffmpeg_and_ffprobe(), reason="ffmpeg/ffprobe not available")
def test_verify_rebuild_from_manifest(tmp_path: Path) -> None:
    """verify --rebuild rebuilds clip rows from manifest and disk (FR-REP-07)."""
    input_file, out_dir, job_id, _probe = _make_job(
        tmp_path,
        {1: ClipState.COMPLETED.value, 2: ClipState.PENDING.value, 3: ClipState.FAILED.value},
    )
    _write_valid_clip(out_dir / "clip_0002.webm")

    write_manifest(
        out_dir,
        job_id,
        [
            {"index": 1, "state": "COMPLETED", "path": str(out_dir / "clip_0001.webm")},
            {"index": 2, "state": "COMPLETED", "path": str(out_dir / "clip_0002.webm")},
            {"index": 3, "state": "FAILED", "path": str(out_dir / "clip_0003.webm")},
        ],
    )

    result = _run_cli(["verify", str(input_file), "--rebuild"], out_dir)
    assert result.exit_code == ExitCode.SUCCESS.value, result.stdout
    assert "Rebuilt" in result.stdout

    clips = load_job_clips(tmp_path / "clipforge" / "clipforge.db", job_id)
    states = {c["index"]: c["state"] for c in clips}
    assert states[1] == ClipState.FAILED.value
    assert states[2] == ClipState.COMPLETED.value


@pytest.mark.skipif(not _has_ffmpeg_and_ffprobe(), reason="ffmpeg/ffprobe not available")
@pytest.mark.parametrize("damaged", [False, True])
def test_verify_rebuild_restores_job_without_readable_database(
    tmp_path: Path, damaged: bool
) -> None:
    input_file, _ = _make_probe(tmp_path)
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    db_path = tmp_path / "clipforge" / "clipforge.db"
    if damaged:
        db_path.parent.mkdir()
        db_path.write_bytes(b"damaged database")
    clip = out_dir / "clip_0001.webm"
    _write_valid_clip(clip)
    write_manifest(
        out_dir,
        5,
        [
            {
                "index": 1,
                "state": "COMPLETED",
                "start_us": 0,
                "duration_us": 10_000_000,
                "path": str(clip),
                "size_bytes": clip.stat().st_size,
            },
            {"index": 2, "state": "COMPLETED", "start_us": 10_000_000, "duration_us": 10_000_000},
        ],
        input_path=str(input_file),
        total_clips=2,
    )

    result = _run_cli(["verify", str(input_file), "--rebuild"], out_dir)
    assert result.exit_code == ExitCode.SUCCESS.value, result.output
    repaired = load_job(db_path, 5)
    assert repaired is not None
    assert repaired["state"] == JobState.COMPLETED_WITH_ISSUES
    assert repaired["completed_clips"] == repaired["failed_clips"] == 1
    rows = load_job_clips(db_path, 5)
    assert rows[1]["state"] == ClipState.FAILED
    assert rows[1]["start_us"] == rows[1]["duration_us"] == 10_000_000
    assert _run_cli(["verify", str(input_file)], out_dir).exit_code == ExitCode.SUCCESS.value
    data = clip.read_bytes()
    clip.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
    mismatch = _run_cli(["verify", str(input_file)], out_dir)
    assert mismatch.exit_code == ExitCode.COMPLETED_WITH_ISSUES.value
    assert "SHA-256 mismatch" in mismatch.output
    if damaged:
        (backup,) = db_path.parent.glob("clipforge-corrupt-*/clipforge.db")
        assert backup.read_bytes() == b"damaged database"


def test_recovery_command_cannot_modify_locked_job(tmp_path: Path) -> None:
    input_file, out_dir, job_id, _ = _make_job(tmp_path)
    db_path = tmp_path / "clipforge" / "clipforge.db"
    set_job_state(db_path, job_id, JobState.PAUSED)
    update_clip_state(db_path, job_id, 2, ClipState.ENCODING)
    with JobLock(out_dir):
        for cmd in ("resume", "cancel"):
            result = _run_cli([cmd, str(input_file)], out_dir)
            assert result.exit_code == ExitCode.USAGE.value
            assert "already running" in result.output
    job = load_job(db_path, job_id)
    assert job is not None and job["state"] == JobState.PAUSED
    assert load_job_clips(db_path, job_id)[1]["state"] == ClipState.ENCODING


def test_database_rebuild_respects_shared_maintenance_lock(tmp_path: Path) -> None:
    input_file, out_dir, job_id, _ = _make_job(tmp_path)
    database = tmp_path / "clipforge" / "clipforge.db"
    write_manifest(
        out_dir,
        job_id,
        [{"index": 1, "state": "FAILED"}],
        input_path=str(input_file),
    )
    with JobLock(database.parent / f".{database.name}.rebuild"):
        result = _run_cli(["verify", str(input_file), "--rebuild"], out_dir)
    assert result.exit_code == ExitCode.USAGE.value
    assert "already running" in result.output
    assert load_job_clips(database, job_id)[0]["state"] == ClipState.COMPLETED.value


# ---------------------------------------------------------------- cancel


def test_cancel_paused_job(tmp_path: Path) -> None:
    """cancel marks a PAUSED job CANCELLED; completed clips stay on disk."""
    input_file, out_dir, job_id, _probe = _make_job(
        tmp_path,
        {1: ClipState.COMPLETED.value, 2: ClipState.PENDING.value, 3: ClipState.PENDING.value},
    )
    set_job_state(tmp_path / "clipforge" / "clipforge.db", job_id, JobState.PAUSED)

    result = _run_cli(["cancel", str(input_file)], out_dir)
    assert result.exit_code == ExitCode.SUCCESS.value, result.stdout
    assert "Cancelled" in result.stdout

    job = load_job(tmp_path / "clipforge" / "clipforge.db", job_id)
    assert job is not None
    assert job["state"] == JobState.CANCELLED.value
    assert (out_dir / "clip_0001.webm").is_file()


def test_cancel_interrupted_job(tmp_path: Path) -> None:
    """cancel marks an INTERRUPTED job CANCELLED."""
    input_file, out_dir, job_id, _probe = _make_job(
        tmp_path,
        {1: ClipState.COMPLETED.value, 2: ClipState.PENDING.value, 3: ClipState.PENDING.value},
    )
    set_job_state(tmp_path / "clipforge" / "clipforge.db", job_id, JobState.INTERRUPTED)

    result = _run_cli(["cancel", str(input_file)], out_dir)
    assert result.exit_code == ExitCode.SUCCESS.value, result.stdout
    assert "Cancelled" in result.stdout

    job = load_job(tmp_path / "clipforge" / "clipforge.db", job_id)
    assert job is not None
    assert job["state"] == JobState.CANCELLED.value


def test_cancel_refused_on_terminal_job(tmp_path: Path) -> None:
    """cancel refuses a COMPLETED job (only PAUSED/INTERRUPTED can be cancelled)."""
    input_file, out_dir, job_id, _probe = _make_job(
        tmp_path,
        {1: ClipState.COMPLETED.value, 2: ClipState.COMPLETED.value, 3: ClipState.COMPLETED.value},
    )
    set_job_state(tmp_path / "clipforge" / "clipforge.db", job_id, JobState.COMPLETED)

    result = _run_cli(["cancel", str(input_file)], out_dir)
    assert result.exit_code == ExitCode.USAGE.value, result.stdout


# ---------------------------------------------------------------- probe --deep-scan


def test_probe_deep_scan_invokes_ffprobe(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """probe --deep-scan runs ffprobe with -count_frames -show_error (FR-INP-06)."""
    input_file, probe = _make_probe(tmp_path)
    _fake_probe_module(monkeypatch, probe)

    captured: list[str] = []

    def fake_sub_run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        captured.extend(argv)
        return subprocess.CompletedProcess(argv, 0, b"", b"")

    monkeypatch.setattr("clipforge.cli.commands.probe.run_bounded", fake_sub_run)

    result = _run_cli(["probe", str(input_file), "--deep-scan"])
    assert result.exit_code == ExitCode.SUCCESS.value, result.stdout
    assert "-count_frames" in captured
    assert "-show_error" in captured
    assert str(input_file) in captured


def test_probe_deep_scan_refuses_missing_input(tmp_path: Path) -> None:
    """probe --deep-scan refuses a nonexistent input (FR-INP-06 validation)."""
    result = _run_cli(["probe", str(tmp_path / "nope.mp4"), "--deep-scan"])
    assert result.exit_code == ExitCode.USAGE.value, result.stdout


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))
