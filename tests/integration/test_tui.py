"""Headless UI tests with an actual preview, split and media verification."""

from __future__ import annotations

import asyncio
import json
import shutil
import signal
import subprocess
import sys
from contextlib import suppress
from pathlib import Path

import psutil  # type: ignore[import-untyped]
import pytest
from textual.widgets import Button, DataTable, Input, Static

from clipforge.core.constants import MAX_CLIP_SIZE_BYTES
from clipforge.tui.app import ClipForgeTUI, Job


def test_workspace_explains_missing_media_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", "")

    async def check() -> None:
        app = ClipForgeTUI()
        async with app.run_test():
            state = str(app.query_one("#state", Static).render())
            assert "Missing ffmpeg, ffprobe. Install FFmpeg and reopen ClipForge." in state

    asyncio.run(check())


def test_narrow_terminal_keeps_job_buttons_within_viewport() -> None:
    async def check() -> None:
        app = ClipForgeTUI()
        async with app.run_test(size=(40, 24)) as pilot:
            assert app.query_one("#source").has_focus
            assert not app.query_one("#sidebar").display
            await pilot.press("tab")
            assert app.query_one("#browse").has_focus
            for button in ("#pause", "#stop", "#verify", "#report"):
                assert app.query_one(button).region.right <= 40
            await pilot.resize_terminal(100, 42)
            await pilot.pause()
            assert app.query_one("#sidebar").display
            assert app.query_one("#preview").region.y == app.query_one("#stop").region.y

    asyncio.run(check())


def test_stop_times_out_and_cleans_up_detached_child(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from clipforge.tui import app as tui

    ready = tmp_path / "child.pid"
    script = (
        "import signal, subprocess, sys, time; from pathlib import Path; "
        "signal.signal(signal.SIGINT, signal.SIG_IGN); "
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'], "
        "start_new_session=True); "
        "Path(sys.argv[1]).write_text(str(child.pid)); time.sleep(30)"
    )
    monkeypatch.setattr(tui, "_CLI", (sys.executable, "-c", script, str(ready)))
    monkeypatch.setattr(tui, "_STOP_GRACE_SECONDS", 0.1, raising=False)

    async def check() -> None:
        app = ClipForgeTUI()
        async with app.run_test(size=(100, 42)):
            app._begin()
            worker = app._run(Job(tmp_path / "input", tmp_path, None), "split", ())
            async with asyncio.timeout(3):
                while app.active_process is None or not ready.is_file() or not ready.read_text():
                    await asyncio.sleep(0.01)
            process = app.active_process
            assert process is not None
            child = psutil.Process(int(ready.read_text()))
            try:
                app.action_interrupt()
                await asyncio.wait_for(worker.wait(), timeout=3)
                assert not app.busy
                assert process.returncode == -signal.SIGKILL
                assert "timed out" in str(app.query_one("#state", Static).render()).lower()
                with suppress(psutil.NoSuchProcess):
                    assert child.status() == psutil.STATUS_ZOMBIE
            finally:
                if process.returncode is None:
                    process.kill()
                with suppress(psutil.NoSuchProcess):
                    child.kill()
                await process.wait()

    asyncio.run(check())


def test_job_uses_distinct_output_modes_and_preserves_paths(tmp_path: Path) -> None:
    job = Job(tmp_path / "- source.mp4", tmp_path / "clips [with spaces]", 2.0)
    preview = job.args(preview=True)
    split = job.args(preview=False)
    assert "--dry-run" in preview and "--json" in preview and "--json-progress" not in preview
    assert "--json-progress" in split and "--json" not in split and "--dry-run" not in split
    assert preview[-2:] == split[-2:] == ("--", str(job.source))
    assert preview[preview.index("--output") + 1] == split[split.index("--output") + 1]


@pytest.mark.skipif(
    not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="requires FFmpeg and FFprobe"
)
def test_tui_previews_and_splits_real_video(tmp_path: Path) -> None:
    source = tmp_path / "demo input.mp4"
    target = tmp_path / "demo output"
    subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=640x360:rate=24:duration=6",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=48000:duration=6",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-c:a",
            "aac",
            "-shortest",
            str(source),
        ],
        check=True,
        timeout=30,
    )

    async def check_ui() -> None:
        from textual.events import Paste

        class InlineRun(ClipForgeTUI):
            def _event(self, event: dict[str, object]) -> None:
                super()._event(event)
                if event["event"] == "clip_start" and event["index"] == 1:
                    table = self.query_one("#live-clips", DataTable)
                    assert table.row_count == 3
                    assert "00:00 → 00:02" in str(table.get_row("1")[1])

        app = InlineRun()
        async with app.run_test(size=(108, 43)) as pilot:
            field = app.query_one("#source", Input)
            field.post_message(Paste(source.as_uri()))
            await pilot.pause()
            assert field.value == str(source)
            app.query_one("#output", Input).value = str(target)
            app.query_one("#duration", Input).value = "2"
            await pilot.pause()
            assert app.query_one("#start", Button).disabled
            await pilot.press("ctrl+p")
            await asyncio.wait_for(app.workers.wait_for_complete(), timeout=30)
            assert "3 planned clips" in str(app.query_one("#plan", Static).render())
            assert "640x360" in str(app.query_one("#media", Static).render())
            assert "━" in str(app.query_one("#timeline", Static).render())
            assert not target.exists()
            assert not app.query_one("#start", Button).disabled
            await pilot.resize_terminal(40, 24)
            app.query_one("#preview", Button).focus()
            await pilot.press("tab")
            start = app.query_one("#start", Button)
            assert start.has_focus and start.region.right <= 40
            assert 0 < start.region.y < 23
            await pilot.resize_terminal(108, 43)

            app.query_one("#duration", Input).value = "3"
            await pilot.pause()
            assert app.query_one("#start", Button).disabled
            app.query_one("#duration", Input).value = "2"
            await pilot.pause()
            assert await pilot.click("#preview")
            await asyncio.wait_for(app.workers.wait_for_complete(), timeout=30)
            await pilot.press("ctrl+g")
            await asyncio.wait_for(app.workers.wait_for_complete(), timeout=90)
            result = str(app.query_one("#state", Static).render())
            assert "Done: 3 clips" in result, result
            assert "3/3 done" in str(app.query_one("#counts", Static).render())
            assert "Deep Verify Passed" not in str(app.query_one("#integrity", Static).render())

    asyncio.run(check_ui())
    clips = list(target.glob("clip_*.webm"))
    assert len(clips) == 3
    assert all(0 < clip.stat().st_size <= MAX_CLIP_SIZE_BYTES for clip in clips)
    checked = subprocess.run(
        [
            sys.executable,
            "-c",
            "from clipforge.cli.main import run; run()",
            "verify",
            "--deep",
            "--output",
            str(target),
            "--",
            str(source),
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert checked.returncode == 0, checked.stdout + checked.stderr


def test_tui_failed_probe_does_not_enable_start(tmp_path: Path) -> None:
    source = tmp_path / "not-a-video.mp4"
    source.write_text("not a video", encoding="utf-8")

    async def check_ui() -> None:
        app = ClipForgeTUI(source)
        async with app.run_test(size=(100, 40)) as pilot:
            assert await pilot.click("#preview")
            await asyncio.wait_for(app.workers.wait_for_complete(), timeout=30)
            assert "Preview failed" in str(app.query_one("#state", Static).render())
            assert app.query_one("#start", Button).disabled

    asyncio.run(check_ui())


def test_source_accepts_terminal_path_formats(tmp_path: Path) -> None:
    import shlex

    from clipforge.tui.files import source_path

    video = tmp_path / "demo buddy's 100% [sample].mp4"
    video.touch()
    simple = tmp_path / "space sample.mp4"
    simple.touch()

    assert source_path(str(video)) == video
    assert source_path(shlex.quote(str(video))) == video
    assert source_path(str(simple).replace(" ", r"\ ")) == simple
    assert source_path(video.as_uri()) == video
    assert source_path(video.as_uri().replace("file:///", "file://localhost/")) == video
    with pytest.raises(ValueError, match="one video"):
        source_path(f"{video.as_uri()}\n{simple.as_uri()}")
    with pytest.raises(ValueError, match="one video"):
        source_path(f"{shlex.quote(str(video))} {shlex.quote(str(simple))}")
    with pytest.raises(ValueError, match="remote"):
        source_path("file://another-host/home/video.mp4")


def test_drop_replaces_existing_input_and_browse_selects_file(tmp_path: Path) -> None:
    from textual.events import Paste

    from clipforge.tui.files import FilePicker

    original = tmp_path / "original.mp4"
    dropped = tmp_path / "dropped video.mp4"
    browsed = tmp_path / "chosen video.mp4"
    for path in (original, dropped, browsed):
        path.touch()
    (tmp_path / "subfolder").mkdir()

    async def check() -> None:
        app = ClipForgeTUI(original)
        async with app.run_test(size=(100, 42)) as pilot:
            field = app.query_one("#source", Input)
            assert field.has_focus
            field.post_message(Paste(dropped.as_uri()))
            await pilot.pause()
            assert field.value == str(dropped)
            field.post_message(Paste(f"{original.as_uri()}\n{browsed.as_uri()}"))
            await pilot.pause()
            assert field.value == str(dropped)
            assert app.query_one("#start", Button).disabled

            await pilot.press("ctrl+o")
            assert isinstance(app.screen, FilePicker)
            picker = app.screen
            await pilot.press("ctrl+o", "ctrl+p", "ctrl+g")
            assert app.screen is picker
            await pilot.press("enter")
            assert app.screen.folder == tmp_path / "subfolder"
            assert await pilot.click("#folder-up")
            await pilot.press("down", "enter")
            assert field.value == str(browsed)
            assert field.has_focus
            await pilot.press("ctrl+q")

    asyncio.run(check())


def _sample(path: Path, seconds: int = 4, size: str = "320x240") -> None:
    subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"testsrc2=size={size}:rate=24:duration={seconds}",
            "-c:v",
            "libx264",
            "-threads",
            "2",
            "-preset",
            "ultrafast",
            str(path),
        ],
        check=True,
        timeout=60,
    )


def _config(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, profile: str) -> None:
    config = tmp_path / "cfg" / "clipforge" / "config.yaml"
    config.parent.mkdir(parents=True)
    config.write_text(
        f"output:\n  profile: {profile}\nquality:\n  metric: none\n"
        "performance:\n  ffmpeg_threads: 2\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config.parent.parent))


@pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="needs FFmpeg")
def test_batch_drop_live_deep_verify_report_and_history(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from textual.events import Paste

    from clipforge.tui.history import JobHistory

    _config(monkeypatch, tmp_path, "fast")
    first = tmp_path / "first space.mp4"
    second = tmp_path / "second space.mp4"
    _sample(first)
    _sample(second)
    target = tmp_path / "batch"

    class Traced(ClipForgeTUI):
        def __init__(self) -> None:
            super().__init__()
            self.events: list[str] = []
            self.saw_live_rows = False

        def _event(self, event: dict[str, object]) -> None:
            super()._event(event)
            self.events.append(str(event["event"]))
            if event["event"] == "progress":
                self.saw_live_rows = (
                    self.query_one("#live-panel").display
                    and self.query_one("#live-clips", DataTable).row_count > 0
                )

    async def check_ui() -> None:
        app = Traced()
        async with app.run_test(size=(110, 52)) as pilot:
            field = app.query_one("#source", Input)
            field.post_message(Paste(first.as_uri() + "\n" + second.as_uri()))
            await pilot.pause()
            assert app.batch == (first, second)
            queue = app.query_one("#video-queue", DataTable)
            assert all("Queued" in str(queue.get_row_at(i)[-1]) for i in range(2))
            app.query_one("#output", Input).value = str(target)
            app.query_one("#duration", Input).value = "2"
            await pilot.pause()
            assert await pilot.click("#preview")
            assert not target.exists()
            assert await pilot.click("#start")
            await asyncio.wait_for(app.workers.wait_for_complete(), timeout=90)
            assert app.batch_result == (2, 0)
            assert app.events.count("batch_input") == 2
            assert "clip_phase" in app.events and "progress" in app.events
            assert app.saw_live_rows
            assert app.query_one("#workspace").has_class("split-view")
            app._handle_command("batch-view")
            await pilot.pause()
            assert all("Done" in str(queue.get_row_at(i)[-1]) for i in range(2))
            queue.focus()
            await pilot.press("home", "enter")
            assert "first space.mp4" in str(app.query_one("#batch-detail", Static).render())
            app._handle_command("verify")
            await asyncio.wait_for(app.workers.wait_for_complete(), timeout=45)
            assert "first space.mp4" in str(app.query_one("#verification-job", Static).render())
            assert "Deep Verify Passed" in str(app.query_one("#integrity", Static).render())
            assert all(
                len(list((target / source.stem).glob("clip_*.webm"))) == 2
                for source in (first, second)
            )

            assert await pilot.click("#history")
            await asyncio.wait_for(app.workers.wait_for_complete(), timeout=20)
            await pilot.pause()
            assert isinstance(app.screen, JobHistory)
            assert app.screen.query_one(DataTable).row_count == 2
            await pilot.press("enter")
            await pilot.pause()
            assert not app.batch
            assert Path(field.value) == second
            assert app.query_one("#output", Input).value == str(target / second.stem)
            assert await pilot.click("#verify")
            await asyncio.wait_for(app.workers.wait_for_complete(), timeout=45)
            assert app.events.count("verify_result") == 4
            assert "Verify finished" in str(app.query_one("#state", Static).render())
            assert "Deep Verify Passed" in str(app.query_one("#integrity", Static).render())
            output_table = app.query_one("#verified-outputs", DataTable)
            assert "Match" in str(output_table.get_row_at(0))
            first_clip = next((target / second.stem).glob("clip_*.webm"))
            damaged = bytearray(first_clip.read_bytes())
            damaged[-1] ^= 1
            first_clip.write_bytes(damaged)
            app._handle_command("verify")
            await asyncio.wait_for(app.workers.wait_for_complete(), timeout=45)
            assert "Deep Verify Passed" not in str(app.query_one("#integrity", Static).render())
            assert any("Mismatch" in str(output_table.get_row_at(i)[4]) for i in range(2))
            second.unlink()
            assert await pilot.click("#report")
            await asyncio.wait_for(app.workers.wait_for_complete(), timeout=20)
            assert "Redacted job report" in str(app.query_one("#state", Static).render())
            (report,) = (target / second.stem).glob("report-redacted-*.json")
            payload = json.loads(report.read_text())
            assert app.recorded_job is not None
            assert payload["job_id"] == app.recorded_job[0]
            assert str(tmp_path) not in json.dumps(payload)

    asyncio.run(check_ui())


@pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="needs FFmpeg")
@pytest.mark.parametrize(("button", "paused"), [("pause", True), ("stop", False)])
def test_active_encode_can_pause_or_stop_then_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, button: str, paused: bool
) -> None:
    _config(monkeypatch, tmp_path, "balanced")
    source = tmp_path / "action sample.mp4"
    target = tmp_path / "action output"
    _sample(source, seconds=8, size="640x360")

    async def check_ui() -> None:
        app = ClipForgeTUI(source)
        async with app.run_test(size=(105, 48)) as pilot:
            app.query_one("#output", Input).value = str(target)
            app.query_one("#duration", Input).value = "2"
            await pilot.pause()
            assert await pilot.click("#preview")
            await asyncio.wait_for(app.workers.wait_for_complete(), timeout=20)
            assert await pilot.click("#start")

            async def wait_for_real_job() -> None:
                while app.active_job_id is None:
                    await asyncio.sleep(0.02)

            await asyncio.wait_for(wait_for_real_job(), timeout=15)
            await pilot.resize_terminal(40, 24)
            app.query_one(f"#{button}", Button).focus()
            await pilot.pause()
            control = app.query_one(f"#{button}", Button)
            assert control.has_focus and control.region.right <= 40
            assert 0 < control.region.y < 23
            # Dispatch the same control as the actual button, without mouse timing.
            app.query_one(f"#{button}", Button).press()
            await pilot.pause()
            await asyncio.wait_for(app.workers.wait_for_complete(), timeout=90)
            state = str(app.query_one("#state", Static).render())
            assert ("Paused" if paused else "Interrupted") in state, state
            assert await pilot.click("#resume")
            await asyncio.wait_for(app.workers.wait_for_complete(), timeout=90)
            assert app.completed == 4 and app.last_job_state == "COMPLETED"

    asyncio.run(check_ui())


def test_multi_drop_requires_local_files(tmp_path: Path) -> None:
    import shlex

    from clipforge.tui.files import dropped_paths

    a, b = tmp_path / "one with spaces.mp4", tmp_path / "two.mp4"
    for file in (a, b):
        file.touch()
    assert dropped_paths(f"{a.as_uri()}\r\n{b.as_uri()}") == (a, b)
    assert dropped_paths(f"{shlex.quote(str(a))} {shlex.quote(str(b))}") == (a, b)
    with pytest.raises(ValueError):
        dropped_paths(f"{a.as_uri()}\nfile://elsewhere/no.mp4")
