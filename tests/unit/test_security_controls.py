"""Use temporary local files and ordinary subprocess output to check defensive boundaries."""

from __future__ import annotations

import os
import stat
import sys
import threading
from pathlib import Path

import pytest

from clipforge.core.errors import UsageError
from clipforge.encoding.exports import read_results, validate_animation
from clipforge.manager.recovery import recover_publications
from clipforge.monitoring.logs import configure_job_logger
from clipforge.storage.db import connect
from clipforge.utils.hashing import fingerprint, sha256_file, source_matches
from clipforge.utils.subprocesses import CommandOutputLimit, CommandStopped, run_bounded


def test_capture_limits_and_cancellation() -> None:
    command = [sys.executable, "-c", "print('test log line')"]
    assert run_bounded(command, timeout=3).stdout == b"test log line\n"
    with pytest.raises(CommandOutputLimit):
        run_bounded(command, timeout=3, stdout_limit=8)
    stop = threading.Event()
    stop.set()
    with pytest.raises(CommandStopped):
        run_bounded(command, timeout=3, stop=stop)


def test_existing_private_files_are_restricted(tmp_path: Path) -> None:
    database = tmp_path / "jobs.db"
    database.touch(mode=0o644)
    with connect(database) as conn:
        assert conn.execute("PRAGMA trusted_schema").fetchone() == (0,)
    assert stat.S_IMODE(database.stat().st_mode) == 0o600

    app_log = tmp_path / "application.log"
    app_log.touch(mode=0o644)
    logger, close = configure_job_logger(tmp_path, 1)
    try:
        logger.info("one entry\nwith a second line")
    finally:
        close()
    assert stat.S_IMODE(app_log.stat().st_mode) == 0o600
    assert app_log.read_text().splitlines()[0].endswith(r"one entry\nwith a second line")
    assert len(app_log.read_text().splitlines()) == 1


def test_portable_export_history_checks_file_and_json(tmp_path: Path) -> None:
    history = tmp_path / "exports.json"
    history.write_text('{"1:gif": {}, "1:gif": {}}', encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate JSON key"):
        read_results(tmp_path)
    history.unlink()
    os.mkfifo(history)
    with pytest.raises(ValueError, match="regular file"):
        read_results(tmp_path)


def test_kept_animation_opens_only_regular_files(tmp_path: Path) -> None:
    output = tmp_path / "saved.gif"
    os.mkfifo(output)
    with pytest.raises(OSError, match="regular file"):
        validate_animation(output, "gif", None)


def test_full_identity_and_legacy_compatibility(tmp_path: Path) -> None:
    source = tmp_path / "source.mp4"
    source.write_bytes(b"0" * (5 * 1024 * 1024))
    full = fingerprint(source)
    legacy = fingerprint(source, legacy=True)
    assert full["sha256"] == sha256_file(source)
    assert source_matches(source, full)
    assert source_matches(source, legacy)
    with source.open("ab") as changed:
        changed.write(b"ordinary local edit")
    assert not source_matches(source, full)
    assert not source_matches(source, legacy)


def test_recovery_keeps_existing_file_and_verified_candidate(tmp_path: Path) -> None:
    scratch = tmp_path / ".clipforge_tmp"
    scratch.mkdir()
    final = tmp_path / "clip_0001.webm"
    final.write_bytes(b"existing content")
    candidate = scratch / "clip_0001.webm.ready"
    candidate.write_bytes(b"completed content")
    records: list[dict[str, object]] = [
        {
            "index": 1,
            "output_path": str(final),
            "state": "COMPLETED",
            "size_bytes": candidate.stat().st_size,
            "sha256": sha256_file(candidate),
        }
    ]
    with pytest.raises(UsageError, match="existing file"):
        recover_publications(tmp_path, records)
    assert final.read_bytes() == b"existing content"
    assert candidate.read_bytes() == b"completed content"
