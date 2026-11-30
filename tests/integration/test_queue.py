"""Integration tests for Phase 12 queue persistence and command (FR-CLI-01)."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any, cast

import pytest
from typer.testing import CliRunner

from clipforge.cli.exit_codes import ExitCode
from clipforge.cli.main import app
from clipforge.core.config import load_config
from clipforge.core.constants import JobState
from clipforge.manager.scheduler import JobResult
from clipforge.probe.ffprobe import FFprobeResult
from clipforge.storage.db import _connect
from clipforge.storage.repo import (
    create_job,
    list_jobs,
    load_job,
    set_job_priority,
    set_job_state,
)
from clipforge.storage.schema import SCHEMA_VERSION, init_schema, schema_version

runner = CliRunner()


def _fresh_db(tmp_path: Path) -> Path:
    db_path = tmp_path / "db" / "clipforge.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with _connect(db_path) as conn:
        init_schema(conn)
    return db_path


def _make_job(db_path: Path, tmp_path: Path, name: str, priority: int = 0) -> int:
    job_id = create_job(
        db_path,
        tmp_path / f"{name}.mp4",
        tmp_path / f"{name}_out",
        {"processing": {}, "output": {}},
    )
    if priority:
        set_job_priority(db_path, job_id, priority)
    return job_id


def test_fresh_schema_has_priority_default_zero(tmp_path: Path) -> None:
    db_path = _fresh_db(tmp_path)
    with _connect(db_path) as conn:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(jobs)")}
        assert "priority" in columns
        assert schema_version(conn) == SCHEMA_VERSION == 2

    job_id = _make_job(db_path, tmp_path, "alpha")
    job = load_job(db_path, job_id)
    assert job is not None
    assert job["priority"] == 0


def test_v1_database_gains_priority_column(tmp_path: Path) -> None:
    db_path = tmp_path / "old" / "clipforge.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), isolation_level=None)
    try:
        conn.executescript(
            """
            CREATE TABLE jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                input_path TEXT NOT NULL,
                output_dir TEXT NOT NULL,
                state TEXT NOT NULL,
                total_clips INTEGER NOT NULL DEFAULT 0,
                completed_clips INTEGER NOT NULL DEFAULT 0,
                failed_clips INTEGER NOT NULL DEFAULT 0,
                review_clips INTEGER NOT NULL DEFAULT 0,
                config_snapshot TEXT NOT NULL,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            );
            INSERT INTO jobs (input_path, output_dir, state, total_clips,
                              completed_clips, failed_clips, review_clips,
                              config_snapshot, created_at, updated_at)
            VALUES ('/old/in.mp4', '/old/out', 'PENDING', 0, 0, 0, 0, '{}', 1.0, 1.0);
            PRAGMA user_version = 1;
            """
        )
        init_schema(conn)
        columns = {row[1] for row in conn.execute("PRAGMA table_info(jobs)")}
        assert "priority" in columns
        assert schema_version(conn) == 2
        row = conn.execute("SELECT priority FROM jobs WHERE input_path = '/old/in.mp4'").fetchone()
        assert row is not None and row[0] == 0
    finally:
        conn.close()


def test_list_jobs_orders_by_priority_then_creation(tmp_path: Path) -> None:
    db_path = _fresh_db(tmp_path)
    low = _make_job(db_path, tmp_path, "low", priority=1)
    high = _make_job(db_path, tmp_path, "high", priority=9)
    default = _make_job(db_path, tmp_path, "default")

    ids = [job["id"] for job in list_jobs(db_path)]
    assert ids == [high, low, default]

    ids = [job["id"] for job in list_jobs(db_path, states=[JobState.PENDING.value])]
    assert ids == [high, low, default]

    ids = [job["id"] for job in list_jobs(db_path, states=[JobState.PROCESSING.value])]
    assert ids == []


def test_set_priority_reorders_and_bumps_updated_at(tmp_path: Path) -> None:
    db_path = _fresh_db(tmp_path)
    first = _make_job(db_path, tmp_path, "first")
    second = _make_job(db_path, tmp_path, "second")
    before = load_job(db_path, second)
    assert before is not None

    set_job_priority(db_path, second, 5)
    after = load_job(db_path, second)
    assert after is not None
    assert after["priority"] == 5
    assert cast(float, after["updated_at"]) >= cast(float, before["updated_at"])
    assert [job["id"] for job in list_jobs(db_path)] == [second, first]


def test_pause_transition_is_reflected_in_listing(tmp_path: Path) -> None:
    db_path = _fresh_db(tmp_path)
    job_id = _make_job(db_path, tmp_path, "pausable")
    set_job_state(db_path, job_id, JobState.PAUSED)
    states = {job["id"]: job["state"] for job in list_jobs(db_path)}
    assert states[job_id] == JobState.PAUSED.value


# -- queue command ---------------------------------------------------------


def _cli_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    db_path = load_config().paths.database
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with _connect(db_path) as conn:
        init_schema(conn)
    return db_path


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


def test_queue_list_shows_jobs_in_priority_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = _cli_db(tmp_path, monkeypatch)
    _make_job(db_path, tmp_path, "low", priority=1)
    _make_job(db_path, tmp_path, "high", priority=9)

    result = runner.invoke(app, ["queue", "list"])

    assert result.exit_code == ExitCode.SUCCESS.value, result.output
    out = result.output
    assert "high.mp4" in out and "low.mp4" in out
    assert out.index("high.mp4") < out.index("low.mp4")


def test_queue_pause_moves_queued_job_to_paused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = _cli_db(tmp_path, monkeypatch)
    job_id = _make_job(db_path, tmp_path, "pausable")
    set_job_state(db_path, job_id, JobState.QUEUED)

    result = runner.invoke(app, ["queue", "pause", str(job_id)])

    assert result.exit_code == ExitCode.SUCCESS.value, result.output
    row = load_job(db_path, job_id)
    assert row is not None and row["state"] == JobState.PAUSED.value


def test_queue_pause_refuses_terminal_job(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = _cli_db(tmp_path, monkeypatch)
    job_id = _make_job(db_path, tmp_path, "finished")
    set_job_state(db_path, job_id, JobState.COMPLETED)

    result = runner.invoke(app, ["queue", "pause", str(job_id)])

    assert result.exit_code == ExitCode.USAGE.value
    assert "cannot pause" in result.output


def test_queue_priority_sets_and_reorders(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = _cli_db(tmp_path, monkeypatch)
    first = _make_job(db_path, tmp_path, "first")
    second = _make_job(db_path, tmp_path, "second")

    result = runner.invoke(app, ["queue", "priority", str(second), "--priority", "5"])

    assert result.exit_code == ExitCode.SUCCESS.value, result.output
    row = load_job(db_path, second)
    assert row is not None and row["priority"] == 5
    assert [job["id"] for job in list_jobs(db_path)] == [second, first]


def test_queue_resume_runs_paused_job(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = _cli_db(tmp_path, monkeypatch)
    input_file = tmp_path / "video.mp4"
    input_file.write_bytes(b"not really a video")
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    job_id = create_job(db_path, input_file, out_dir, {})
    set_job_state(db_path, job_id, JobState.PAUSED)

    calls: dict[str, Any] = {}

    def fake_probe(path: Path) -> FFprobeResult:
        return _probe_result()

    def fake_run_job(**kwargs: Any) -> JobResult:
        calls["job_id"] = kwargs["job_id"]
        total = cast(int, kwargs["plan"].clip_count)
        return JobResult(
            input_path=input_file,
            output_dir=out_dir,
            state=JobState.COMPLETED,
            clip_results=[],
            total_clips=total,
            completed_clips=total,
            failed_clips=0,
            review_clips=0,
        )

    monkeypatch.setattr("clipforge.cli.commands.queue.run_ffprobe", fake_probe)
    monkeypatch.setattr("clipforge.cli.commands.queue.run_job", fake_run_job)

    result = runner.invoke(app, ["queue", "resume", str(job_id)])

    assert result.exit_code == ExitCode.SUCCESS.value, result.output
    assert calls["job_id"] == job_id
