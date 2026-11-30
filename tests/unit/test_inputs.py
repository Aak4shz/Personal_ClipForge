"""Unit tests for batch input expansion (Phase 12, FR-INP-01/02)."""

from __future__ import annotations

from pathlib import Path

from clipforge.cli.inputs import expand_inputs


def test_folder_scan_accepts_videos_and_ignores_other_files(tmp_path: Path) -> None:
    (tmp_path / "a.mp4").write_bytes(b"x")
    (tmp_path / "b.mkv").write_bytes(b"x")
    (tmp_path / "notes.txt").write_text("not a video")

    accepted, rejected = expand_inputs([tmp_path], recursive=False)
    assert accepted == [tmp_path / "a.mp4", tmp_path / "b.mkv"]
    assert rejected == []


def test_recursive_scan_finds_nested_videos(tmp_path: Path) -> None:
    nested = tmp_path / "nested"
    nested.mkdir()
    (tmp_path / "top.mp4").write_bytes(b"x")
    (nested / "deep.mov").write_bytes(b"x")

    flat, _ = expand_inputs([tmp_path], recursive=False)
    deep, _ = expand_inputs([tmp_path], recursive=True)
    assert flat == [tmp_path / "top.mp4"]
    assert deep == sorted([tmp_path / "top.mp4", nested / "deep.mov"])


def test_explicit_file_is_accepted_even_without_known_extension(tmp_path: Path) -> None:
    weird = tmp_path / "clip.data"
    weird.write_bytes(b"x")
    accepted, rejected = expand_inputs([weird], recursive=False)
    assert accepted == [weird]
    assert rejected == []


def test_missing_path_is_rejected_not_fatal(tmp_path: Path) -> None:
    missing = tmp_path / "nope.mp4"
    accepted, rejected = expand_inputs([missing], recursive=False)
    assert accepted == []
    assert len(rejected) == 1
    assert "not found" in rejected[0]


def test_empty_folder_is_rejected(tmp_path: Path) -> None:
    accepted, rejected = expand_inputs([tmp_path], recursive=False)
    assert accepted == []
    assert len(rejected) == 1
    assert "no video files" in rejected[0]


def test_duplicate_inputs_are_deduplicated(tmp_path: Path) -> None:
    video = tmp_path / "a.mp4"
    video.write_bytes(b"x")
    accepted, rejected = expand_inputs([video, video, tmp_path], recursive=False)
    assert accepted == [video]
    assert rejected == []
