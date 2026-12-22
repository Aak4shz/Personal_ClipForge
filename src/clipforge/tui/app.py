"""Terminal workspace with media processing in a separate worker."""

from __future__ import annotations

import asyncio
import json
import math
import os
import shutil
import signal
import sys
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from tempfile import mkstemp
from typing import Any, ClassVar

import psutil  # type: ignore[import-untyped]
from rich.text import Text
from textual import on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import VerticalScroll
from textual.events import Paste, Resize
from textual.widgets import Button, DataTable, Input, ProgressBar, RichLog, Static
from textual.widgets.data_table import RowDoesNotExist

from clipforge import __version__
from clipforge.cli.exit_codes import ExitCode
from clipforge.core.constants import MAX_CLIP_SIZE_BYTES, MIB
from clipforge.storage.job_metadata import MetadataError
from clipforge.storage.manifest import manifest_clips, read_manifest
from clipforge.tui.exports import ClipExports
from clipforge.tui.files import FilePicker, VideoInput, source_path
from clipforge.tui.history import JobHistory
from clipforge.tui.workspace import (
    CYAN,
    LAVENDER,
    MINT,
    MUTED,
    RED,
    WORKSPACE_CSS,
    compose_workspace,
    preview_text,
    timecode,
    timeline,
)

_CLI = (sys.executable, "-c", "from clipforge.cli.main import run; run()")
_STDERR_LIMIT = 12_000
_STOP_GRACE_SECONDS = 10


@dataclass(frozen=True)
class Job:
    """Normalized parameters shared by the preview and actual split."""

    source: Path
    output: Path
    duration: float | None
    batch: tuple[Path, ...] = ()

    def args(self, *, preview: bool) -> tuple[str, ...]:
        duration = () if self.duration is None else ("--duration", str(self.duration))
        if self.batch:
            if preview:
                raise ValueError("Batch uses a file-list review, not a dry run.")
            return (
                "batch",
                "--yes",
                "--json-progress",
                "--output",
                str(self.output),
                *duration,
                "--",
                *(str(path) for path in self.batch),
            )
        mode = ("--dry-run", "--json") if preview else ("--json-progress",)
        return ("split", *mode, "--output", str(self.output), *duration, "--", str(self.source))


async def _start_cli(args: tuple[str, ...]) -> asyncio.subprocess.Process:
    return await asyncio.create_subprocess_exec(
        *_CLI,
        *args,
        limit=256 * 1024,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        stdin=asyncio.subprocess.DEVNULL,
        start_new_session=True,
        env=dict(os.environ, PYTHONUNBUFFERED="1", NO_COLOR="1"),
    )


def _cli_children(process: asyncio.subprocess.Process) -> set[psutil.Process]:
    if process.returncode is None:
        with suppress(psutil.NoSuchProcess, psutil.AccessDenied):
            return set(psutil.Process(process.pid).children(recursive=True))
    return set()


def _kill_cli(process: asyncio.subprocess.Process, children: set[psutil.Process]) -> None:
    # FFmpeg runs in its own process group, so killing the CLI group alone misses it.
    descendants = children | _cli_children(process)
    if process.returncode is None:
        with suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
    for child in descendants:
        with suppress(psutil.NoSuchProcess, psutil.AccessDenied):
            child.kill()


async def _stop_cli(process: asyncio.subprocess.Process) -> None:
    """Let ClipForge record an interruption; kill the job group if it won't exit."""
    if process.returncode is not None:
        return
    children = _cli_children(process)
    with suppress(ProcessLookupError):
        process.send_signal(signal.SIGINT)
    try:
        await asyncio.wait_for(process.communicate(), timeout=_STOP_GRACE_SECONDS)
    except TimeoutError:
        _kill_cli(process, children)
        await process.communicate()


async def _run_cli(
    args: tuple[str, ...], read: Callable[[asyncio.subprocess.Process], Awaitable[None]]
) -> int:
    process = await _start_cli(args)
    try:
        await read(process)
        return await process.wait()
    finally:
        await _stop_cli(process)


@dataclass
class ClipRow:
    start_us: int | None = None
    duration_us: int | None = None
    size: int | None = None
    state: str = "○ Queued"
    error: str = ""
    percent: float | None = None
    filename: str | None = None
    has_digest: bool = False
    published: bool = False

    def display(self, index: int) -> tuple[Text, ...]:
        bounds = "—"
        if self.start_us is not None and self.duration_us is not None:
            start = timecode(self.start_us)
            end = timecode(self.start_us + self.duration_us)
            bounds = f"{start} → {end}"
        percent = f" {self.percent:.0f}%" if self.percent is not None else ""
        return (
            Text(f"{index:02}"),
            Text(bounds),
            Text(_size(self.size)),
            _status(self.state + percent),
            Text(self.error[:160]),
        )


@dataclass
class VideoRun:
    source: Path
    output: Path
    job_id: int | None = None
    state: str = "○ Queued"
    diagnostic: str = ""
    overall: float | None = None
    total: int = 0
    clips: dict[int, ClipRow] = field(default_factory=dict)

    def read_records(self) -> dict[str, object]:
        """Read the worker's atomically published snapshot when available."""
        with suppress(MetadataError, OSError, ValueError):
            manifest = read_manifest(self.output)
            if manifest is not None and (
                manifest.get("job_id") == self.job_id
                if self.job_id is not None
                else manifest.get("input_path") == str(self.source)
            ):
                for index, row in manifest_clips(manifest).items():
                    start, duration, size = (
                        row.get("start_us"),
                        row.get("duration_us"),
                        row.get("size_bytes"),
                    )
                    state = str(row.get("state", ""))
                    path = row.get("path")
                    published = state in {"COMPLETED", "NEEDS_REVIEW"}
                    self.clips[index] = ClipRow(
                        start_us=start if isinstance(start, int) else None,
                        duration_us=duration if isinstance(duration, int) else None,
                        size=size if isinstance(size, int) and size > 0 else None,
                        state=_clip_state(state),
                        error=str(row.get("error") or ""),
                        percent=100.0 if published else None,
                        filename=Path(path).name if isinstance(path, str) else None,
                        has_digest=bool(row.get("sha256")),
                        published=published,
                    )
                return manifest
        return {}


def _status(text: str) -> Text:
    return Text(text, style={"✓": MINT, "✗": RED, "●": CYAN, "○": MUTED}.get(text[:1], LAVENDER))


def _clip_state(state: str) -> str:
    return {
        "COMPLETED": "✓ Encode checked",
        "NEEDS_REVIEW": "△ Needs review",
        "PENDING": "○ Queued",
        "SKIPPED": "○ Skipped",
        "CANCELLED": "○ Cancelled",
        "FAILED": "✗ Failed",
        "FAILED_SIZE": "✗ Size limit",
        "FAILED_LIMIT": "✗ Retry limit",
    }.get(state, state.replace("_", " ").title() or "—")


def _size(size: int | None) -> str:
    return f"{size / MIB:.2f} MiB" if size is not None else "—"


class ClipForgeTUI(App[None]):
    """Plan and monitor encoding jobs without blocking the UI."""

    TITLE = f"Personal ClipForge · v{__version__}"
    SUB_TITLE = "LIVE WORKSPACE"
    ENABLE_COMMAND_PALETTE = False
    BINDINGS: ClassVar[list[Binding | tuple[str, str] | tuple[str, str, str]]] = [
        Binding("ctrl+o", "browse", "Browse"),
        Binding("ctrl+p", "preview_job", "Preview"),
        Binding("ctrl+g", "start_job", "Start"),
        Binding("ctrl+x", "interrupt", "Stop"),
        Binding("ctrl+q", "safe_quit", "Quit", priority=True),
        Binding("ctrl+c", "safe_quit", "Quit", show=False, priority=True),
    ]
    CSS = WORKSPACE_CSS

    def __init__(self, source: Path | None = None) -> None:
        super().__init__()
        self.initial_source = source
        self.previewed: Job | None = None
        self.busy = False
        self.total = self.completed = self.review = self.failed = 0
        self.saw_end = False
        self.batch: tuple[Path, ...] = ()
        self.active_process: asyncio.subprocess.Process | None = None
        self.stop_timeout: asyncio.TimerHandle | None = None
        self.interrupt_requested = False
        self.stop_timed_out = False
        self.batch_result: tuple[int, int] | None = None
        self.active_job_id: int | None = None
        self.run_command = ""
        self.last_job_state: str | None = None
        self.pause_requested = False
        self.recorded_job: tuple[int, Path, Path] | None = None
        self.view = "split"
        self.plan: dict[str, Any] | None = None
        self.video: VideoRun | None = None
        self.videos: dict[Path, VideoRun] = {}
        self.batch_root: Path | None = None
        self.selected_video: VideoRun | None = None
        self.checks: dict[int, list[str]] = {}
        self.verdict = "Deep verification has not run."

    def compose(self) -> ComposeResult:
        yield from compose_workspace(self.initial_source)

    def on_mount(self) -> None:
        self.query_one("#source", Input).focus()
        for name in ("live-clips", "batch-clips"):
            table = self.query_one(f"#{name}", DataTable)
            for key, title in zip(
                ("id", "range", "size", "status", "diagnostic"),
                ("Clip", "Range", "Output", "Status", "Diagnostic"),
                strict=True,
            ):
                table.add_column(title, key=key)
        self.query_one("#video-queue", DataTable).add_columns("Video", "Clips", "Overall", "State")
        self.query_one("#verified-outputs", DataTable).add_columns(
            "File", "Duration", "Saved size", "4 MiB limit", "SHA-256", "Result"
        )
        self._stage(0)
        self._render_verification()
        missing = [tool for tool in ("ffmpeg", "ffprobe") if shutil.which(tool) is None]
        engine = Text("ENGINE\n", style=LAVENDER)
        for tool, name in (("ffmpeg", "FFmpeg"), ("ffprobe", "FFprobe")):
            engine.append(_status(f"✗ {name} missing" if tool in missing else f"✓ {name} ready"))
            engine.append("\n")
        engine.append("\nOUTPUT\n", LAVENDER)
        engine.append("WebM · VP9\n4 MiB hard limit", MUTED)
        self.query_one("#sidebar-info", Static).update(engine)
        if missing:
            self._state(f"Missing {', '.join(missing)}. Install FFmpeg and reopen ClipForge.")
        else:
            self.query_one("#progress").display = False

    def on_resize(self, event: Resize) -> None:
        self.set_class(event.size.width < 100, "compact")
        if self.plan is not None:
            self.call_after_refresh(self._draw_timeline)

    def on_paste(self, event: Paste) -> None:
        if not self.busy and len(self.screen_stack) == 1 and self.view == "split":
            self.query_one("#source", Input).post_message(Paste(event.text))

    def _state(self, text: str) -> None:
        self.query_one("#state", Static).update(text)

    def _write_log(self, text: str) -> None:
        self.query_one("#log", RichLog).write(f"{datetime.now():%H:%M:%S}  {text}")

    def _stage(self, active: int, *, passed: bool = False) -> None:
        steps = Text()
        for index, label in enumerate(("Select", "Review", "Encode", "Verify")):
            if index:
                steps.append("\u00a0─\u00a0", MUTED)
            if index < active or passed:
                steps.append(f"✓ {label}", MINT)
            elif index == active:
                steps.append(f"● {label}", f"bold {CYAN if index == 2 else LAVENDER}")
            else:
                steps.append(f"○ {label}", MUTED)
        self.query_one("#stage", Static).update(steps)

    def _draw_timeline(self) -> None:
        if self.plan is not None:
            widget = self.query_one("#timeline", Static)
            widget.update(timeline(self.plan, widget.content_size.width))

    def _show(self, view: str, *, focus: bool = True) -> None:
        self.view = view
        workspace = self.query_one("#workspace", VerticalScroll)
        for name, ids in (
            ("split", ("new-view", "nav-split")),
            ("batch", ("batch-view", "nav-batch")),
            ("verification", ("verification-view", "nav-verify")),
        ):
            workspace.set_class(view == name, f"{name}-view")
            for button in ids:
                self.query_one(f"#{button}", Button).set_class(view == name, "selected")
        if view == "batch":
            self.query_one("#batch-scope", Static).update(
                f"{len(self.videos)} videos · output root {self.batch_root or self._batch_output()}"
                if self.videos
                else "Add videos from the split workspace."
            )
            self._batch_details()
        elif view == "verification":
            self._render_verification()
        self._sync_job()
        if focus:
            self.query_one(
                {
                    "split": "#stop"
                    if self.busy
                    else "#source"
                    if self.video is None
                    else "#verify",
                    "batch": "#video-queue",
                    "verification": "#verified-outputs",
                }[view]
            ).focus()
        workspace.scroll_home(animate=False)

    def _sync_job(self) -> None:
        workspace = self.query_one("#workspace", VerticalScroll)
        workspace.set_class(self.video is not None, "has-run")
        workspace.set_class(self.busy, "running")
        job_id = self.recorded_job[0] if self.recorded_job is not None else None
        if self.view == "batch" and self.selected_video is not None:
            job_id = self.selected_video.job_id
        workspace.set_class(job_id is not None, "has-job")
        self.query_one("#action-job-id", Static).update(
            f"Job #{job_id}" if job_id is not None else ""
        )
        self.query_one("#input-heading", Static).update(
            "INPUT / ACTIVE VIDEO" if self.video is not None else "INPUT / SELECTED VIDEO"
        )

    def _reset_review(self) -> None:
        self.previewed = None
        self.video = None
        self.plan = None
        self.checks.clear()
        self.verdict = "Deep verification has not run."
        self.recorded_job = None
        self.total = self.completed = self.review = self.failed = 0
        self.run_command = ""
        self._sync_job()
        self._stage(0)
        self.query_one("#progress").display = False
        self.query_one("#plan", Static).update("Preview the split before starting.")
        self.query_one("#timeline", Static).update("")
        self.query_one("#media", Static).update("Choose a video to review")
        self.query_one("#output-meta", Static).update("WebM · VP9 · 4 MiB limit")
        self._counts()
        self._live("")

    def _show_media(self, source: Path, output: Path) -> None:
        text = Text(source.name, style="bold")
        if self.plan is not None:
            media = self.plan["feasibility"]
            text.append(
                f"\u00a0· {media['width']}x{media['height']} · {media['fps']:g} fps"
                f" · {self.plan['total_duration_seconds']:g}s",
                MUTED,
            )
        self.query_one("#media", Static).update(text)
        self.query_one("#output-meta", Static).update(f"{output} · 4 MiB per WebM clip")

    def _clip_table(self, name: str, video: VideoRun | None) -> None:
        table = self.query_one(f"#{name}", DataTable)
        table.clear()
        if video is not None:
            for index, row in sorted(video.clips.items()):
                table.add_row(*row.display(index), key=str(index))

    def _update_clip(self, video: VideoRun, index: int) -> None:
        row = video.clips[index].display(index)
        names = ["live-clips"]
        if self.view == "batch" and (self.selected_video or self.video) is video:
            names.append("batch-clips")
        for name in names:
            table = self.query_one(f"#{name}", DataTable)
            try:
                table.get_row(str(index))
            except RowDoesNotExist:
                table.add_row(*row, key=str(index))
            else:
                for key, value in zip(
                    ("id", "range", "size", "status", "diagnostic"), row, strict=True
                ):
                    table.update_cell(str(index), key, value, update_width=True)

    def _batch_details(self) -> None:
        video = self.selected_video or self.video
        if video is not None and self.videos.get(video.source) is not video:
            video = None
        self.query_one("#batch-detail", Static).update(
            f"{video.source.name} · {video.state}"
            + (f"\n{video.diagnostic}" if video.diagnostic else "")
            if video
            else "Select a video to see its clips."
        )
        self._clip_table("batch-clips", video)

    def _queue(self, changed: VideoRun | None = None) -> None:
        table = self.query_one("#video-queue", DataTable)
        if changed is None:
            table.clear()
        for video in self.videos.values() if changed is None else (changed,):
            values = (
                Text(video.source.name),
                Text(str(video.total) if video.total else "—"),
                Text(f"{video.overall:.0f}%" if video.overall is not None else "—"),
                _status(video.state),
            )
            key = str(video.source)
            if changed is None:
                table.add_row(*values, key=key)
            else:
                for column, value in zip(table.columns, values, strict=True):
                    table.update_cell(key, column, value, update_width=True)

    @on(DataTable.RowSelected, "#video-queue")
    def _select_video(self, event: DataTable.RowSelected) -> None:
        if event.row_key.value is not None:
            self.selected_video = self.videos[Path(event.row_key.value)]
            self._batch_details()
            self._sync_job()

    def _render_verification(self) -> None:
        table = self.query_one("#verified-outputs", DataTable)
        table.clear()
        video = self.video
        job_label = f"Job #{video.job_id} · " if video and video.job_id is not None else ""
        self.query_one("#verification-job", Static).update(
            f"{job_label}{video.source.name} · {video.output}" if video else "Choose a saved job."
        )
        published_passed = 0
        if video is not None:
            for index in sorted(video.clips.keys() | self.checks.keys()):
                row = video.clips.get(index, ClipRow())
                issues = self.checks.get(index)
                passed = issues == [] and row.published
                published_passed += passed
                label = (
                    row.state
                    if issues is None
                    else (
                        "✗ Mismatch" if issues else "✓ Checks passed" if passed else "○ No output"
                    )
                )
                limit = "—"
                if passed:
                    limit = "✓ Pass"
                elif issues and any("outside the allowed range" in reason for reason in issues):
                    limit = "✗ Failed"
                elif issues is None and row.published and row.size is not None:
                    limit = "Within cap (saved)" if row.size <= MAX_CLIP_SIZE_BYTES else "Over cap"
                digest = "—"
                if issues and "SHA-256 mismatch" in issues:
                    digest = "✗ Mismatch"
                elif passed and row.has_digest:
                    digest = "✓ Match"
                duration = (
                    f"{row.duration_us / 1_000_000:g}s" if row.duration_us is not None else "—"
                )
                table.add_row(
                    Text(row.filename or f"Clip {index:02}"),
                    Text(duration),
                    Text(_size(row.size)),
                    _status(limit),
                    _status(digest),
                    _status(label),
                )
        self.query_one("#integrity", Static).update(
            Text.assemble(
                _status(self.verdict),
                f"\n{self.completed}/{self.total or '—'} encodes complete"
                f" · {published_passed} output checks passed"
                f" · {self.review} to review · {self.failed} failed",
            )
        )

    def _job(self) -> Job:
        source = (
            self.batch[0] if self.batch else source_path(self.query_one("#source", Input).value)
        )
        output = self.query_one("#output", Input).value.strip()
        target = Path(output or ("." if self.batch else source.stem)).expanduser().resolve()
        if target.exists() and not target.is_dir():
            raise ValueError(f"Output is not a folder: {target}")
        raw_duration = self.query_one("#duration", Input).value.strip()
        duration = None
        if raw_duration:
            try:
                duration = float(raw_duration)
            except ValueError:
                raise ValueError("Clip duration must be a positive number of seconds.") from None
            if not math.isfinite(duration) or duration <= 0:
                raise ValueError("Clip duration must be a positive number of seconds.")
        return Job(source, target, duration, self.batch)

    def _set_busy(self, busy: bool) -> None:
        self.busy = busy
        self._sync_job()
        for input_field in self.query(Input):
            input_field.disabled = busy
        self.query_one("#browse", Button).disabled = busy
        self.query_one("#preview", Button).disabled = busy
        self.query_one("#start", Button).disabled = busy or self.previewed is None
        self.query_one("#clear", Button).disabled = busy or not self.batch
        self.query_one("#stop", Button).disabled = not busy or self.interrupt_requested
        self.query_one("#pause", Button).disabled = (
            not busy
            or self.active_job_id is None
            or self.run_command not in {"split", "resume"}
            or self.pause_requested
            or self.interrupt_requested
        )
        self.query_one("#pause", Button).display = self.run_command in {"", "split", "resume"}
        for name in ("add", "history", "exports", "resume", "retry", "verify", "report"):
            self.query_one(f"#{name}", Button).disabled = busy

    @on(Input.Changed)
    def _field_changed(self, event: Input.Changed | None = None) -> None:
        if self.busy:
            return
        if self.previewed is not None:
            self.previewed = None
            self.plan = None
            self.query_one("#plan", Static).update("Settings changed. Preview again.")
            self.query_one("#timeline", Static).update("")
            self.query_one("#start", Button).disabled = True
            self._stage(0)
        if event is not None and self.video is None and event.input.id == "source":
            self.query_one("#media", Static).update(
                Path(event.value).name if event.value else "Choose a video to review"
            )

    def _batch_selection(self, paths: tuple[Path, ...]) -> None:
        if len(paths) > 100:
            self._state("Select up to 100 videos per batch.")
            return
        self.batch = paths
        self.batch_root = None
        self.videos = {path: VideoRun(path, self._batch_output()) for path in paths}
        self.selected_video = None
        self._queue()
        self.query_one("#batch-label", Static).update(
            f"Batch: {len(paths)} video(s) selected" if paths else "Single video mode"
        )
        self.query_one("#preview", Button).label = "Review batch" if paths else "Preview split"
        self.query_one("#start", Button).label = "Start batch" if paths else "Start split"
        self._field_changed()
        self._set_busy(False)

    def _batch_output(self) -> Path:
        return Path(self.query_one("#output", Input).value.strip() or ".").expanduser()

    @on(VideoInput.BatchDropped)
    def _batch_dropped(self, event: VideoInput.BatchDropped) -> None:
        if not self.busy:
            self._batch_selection(tuple(dict.fromkeys((*self.batch, *event.paths))))

    @on(Button.Pressed)
    def _button_pressed(self, event: Button.Pressed) -> None:
        self._handle_command(event.button.id)

    def action_preview_job(self) -> None:
        self._handle_command("preview")

    def action_start_job(self) -> None:
        self._handle_command("start")

    def _handle_command(self, command: str | None) -> None:
        if len(self.screen_stack) != 1:
            return
        if command in {"new-view", "nav-split", "settings-view", "new-split"}:
            if not self.busy and (
                command in {"settings-view", "new-split"}
                or (command == "new-view" and self.view == "split" and self.video is not None)
            ):
                self._reset_review()
                if command != "settings-view":
                    self._batch_selection(())
                    for name in ("source", "output", "duration"):
                        self.query_one(f"#{name}", Input).value = ""
                    self.query_one("#log", RichLog).clear()
                    self._state("Ready")
                self._set_busy(False)
            self._show("split")
            if command == "settings-view" and not self.busy:
                self.query_one("#duration", Input).focus()
            return
        if command in {"batch-view", "nav-batch"}:
            self._show("batch")
            return
        if command in {"verification-view", "nav-verify", "reports-view"}:
            if not self.busy and self.view == "batch":
                selected = self.selected_video or self.video
                if selected is not None and selected.job_id is not None:
                    self._load_recorded((selected.job_id, selected.source, selected.output))
                    self.selected_video = selected
            self._show("verification")
            if command == "reports-view" and not self.busy:
                self.query_one("#report", Button).focus()
            return
        if command == "stop":
            self.action_interrupt()
            return
        if command == "pause":
            if (
                self.busy
                and self.run_command in {"split", "resume"}
                and self.active_job_id is not None
                and not self.pause_requested
            ):
                self.pause_requested = True
                self._set_busy(True)
                self._pause_job(self.active_job_id)
            return
        if self.busy:
            return
        if command == "browse":
            self.action_browse()
            return
        if command == "drop-title":
            self.query_one("#source", Input).focus()
            return
        if command == "clear":
            self._batch_selection(())
            return
        if command in {"history", "history-view"}:
            self._set_busy(True)
            self._history()
            return
        if self.view == "batch" and command in {"resume", "retry", "verify", "report", "exports"}:
            selected = self.selected_video or self.video
            if selected is None or selected.job_id is None:
                self._state("Select a video with a recorded job.")
                return
            item = (selected.job_id, selected.source, selected.output)
            if self.recorded_job != item:
                self._load_recorded(item)
        if command == "exports":
            folder = self.query_one("#output", Input).value.strip()
            if self.recorded_job is not None:
                folder = str(self.recorded_job[2])
            if not folder:
                self._state("Open Jobs and select a saved job first.")
                return
            self.push_screen(ClipExports(Path(folder)))
            return
        if command == "add":
            try:
                path = source_path(self.query_one("#source", Input).value)
                self._batch_selection(tuple(dict.fromkeys((*self.batch, path))))
            except (ValueError, OSError, RuntimeError) as error:
                self._state(str(error))
            return
        try:
            if command in {"resume", "retry", "verify", "report"} and self.recorded_job is not None:
                _, source, output = self.recorded_job
                job = Job(source, output, None)
            else:
                job = self._job()
        except (ValueError, OSError, RuntimeError) as error:
            self._state(str(error))
            return
        if command == "preview":
            if self.video is not None:
                self._reset_review()
            self.previewed = None
            self._show("split", focus=False)
            if job.batch:
                listing = "\n".join("  " + str(path) for path in job.batch[:8])
                if len(job.batch) > 8:
                    listing += f"\n  … plus {len(job.batch) - 8} more"
                self.query_one("#plan", Static).update(
                    f"{len(job.batch)} videos selected · output root: {job.output}\n"
                    f"{listing}\nFiles are probed when the batch starts."
                )
                self._state("Batch ready. No clips were created.")
                self._show_media(job.source, job.output)
                self._stage(1)
                self.previewed = job
                self._set_busy(False)
            else:
                self.query_one("#plan", Static).update("Planning…")
                self._begin()
                self._preview(job)
        elif command == "start" and job == self.previewed:
            self.previewed = None
            self._show("split", focus=False)
            self._begin()
            self._run(job, "batch" if job.batch else "split", job.args(preview=False))
        elif command in {"resume", "retry", "verify", "report"}:
            if job.batch:
                self._state("Open Jobs and select a single recorded job first.")
                return
            options = {
                "resume": ("--json-progress",),
                "retry": ("--failed", "--needs-review", "--json-progress"),
                "verify": ("--deep", "--json-progress"),
                "report": ("--redact",),
            }[command]
            if command == "verify":
                self._show("verification", focus=False)
            elif command != "report":
                self._show("split", focus=False)
            self._begin()
            if command == "report" and self.recorded_job is not None:
                args = (command, *options, "--job-id", str(self.recorded_job[0]))
            else:
                args = (command, *options, "--output", str(job.output), "--", str(job.source))
            self._run(
                job,
                command,
                args,
            )

    def _begin(self) -> None:
        self.interrupt_requested = False
        self.stop_timed_out = False
        self.pause_requested = False
        self.active_job_id = None
        self._set_busy(True)

    def _load_recorded(self, item: tuple[int, Path, Path]) -> None:
        self._reset_review()
        job_id, source, output = item
        self.recorded_job = item
        self.video = VideoRun(source, output, job_id)
        self.query_one("#source", Input).value = str(source)
        self.query_one("#output", Input).value = str(output)
        self._refresh_record(self.video)
        self._show_media(source, output)
        self._clip_table("live-clips", self.video)
        self._sync_job()
        self._counts()
        self._stage(3)
        self._render_verification()

    def _refresh_record(self, video: VideoRun) -> dict[str, object]:
        manifest = video.read_records()
        for key, attr in (
            ("job_id", "job_id"),
            ("total_clips", "total"),
            ("completed_clips", "completed"),
            ("review_clips", "review"),
            ("failed_clips", "failed"),
        ):
            value = manifest.get(key)
            if isinstance(value, int):
                if attr == "job_id":
                    video.job_id = value
                else:
                    setattr(self, attr, value)
        if video.job_id is not None:
            self.recorded_job = (video.job_id, video.source, video.output)
        return manifest

    @work(exit_on_error=False)
    async def _pause_job(self, job_id: int) -> None:
        try:
            process = await _start_cli(("queue", "pause", str(job_id)))
            try:
                stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=10)
            finally:
                await _stop_cli(process)
            self._write_log((stdout + stderr)[-_STDERR_LIMIT:].decode(errors="replace"))
            if process.returncode == 0:
                if self.busy and self.active_job_id == job_id:
                    self._live("Pause requested · the current clip will finish")
            else:
                self.pause_requested = False
                self._set_busy(self.busy)
        except (OSError, TimeoutError) as error:
            self.pause_requested = False
            self._set_busy(self.busy)
            self._write_log(f"Could not pause: {error}")

    @work(exit_on_error=False)
    async def _history(self) -> None:
        self._state("Reading recorded jobs…")
        try:
            process = await _start_cli(("status", "--json"))
            try:
                stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=15)
            finally:
                await _stop_cli(process)
            if process.returncode != 0:
                self._state(f"Could not read jobs (exit {process.returncode}).")
                self._write_log(stderr[-_STDERR_LIMIT:].decode(errors="replace"))
                return
            jobs = json.loads(stdout)["jobs"]
            if not jobs:
                self._state("No jobs recorded yet.")
                return
            jobs.sort(key=lambda job: job["id"], reverse=True)

            def selected(item: tuple[int, Path, Path] | None) -> None:
                if item is not None:
                    self._batch_selection(())
                    self._load_recorded(item)
                    self._state(
                        "Job loaded. Choose GIF / Stickers, Resume, Retry, Verify or Report."
                    )

            self._state(f"{len(jobs)} recorded job(s)")
            self._set_busy(False)
            self.push_screen(JobHistory(jobs[:200]), selected)
        except (TimeoutError, OSError, TypeError, KeyError, ValueError) as error:
            self._state(f"Could not load job history: {error}")
        finally:
            if self.busy:
                self._set_busy(False)

    def action_interrupt(self) -> None:
        process = self.active_process
        if not self.busy or self.interrupt_requested:
            return
        self.interrupt_requested = True
        self._set_busy(True)
        self._state("Stopping safely…")
        if process is not None and process.returncode is None:
            self._interrupt_cli(process)

    def _interrupt_cli(self, process: asyncio.subprocess.Process) -> None:
        children = _cli_children(process)
        with suppress(ProcessLookupError):
            process.send_signal(signal.SIGINT)

        def force_stop() -> None:
            self.stop_timed_out = True
            _kill_cli(process, children)

        self.stop_timeout = asyncio.get_running_loop().call_later(_STOP_GRACE_SECONDS, force_stop)

    def _finish_cli(self) -> None:
        if self.stop_timeout is not None:
            self.stop_timeout.cancel()
            self.stop_timeout = None
        self.active_process = None
        self._set_busy(False)

    def action_browse(self) -> None:
        if self.busy or len(self.screen_stack) != 1:
            return
        field = self.query_one("#source", Input)
        try:
            folder = source_path(field.value).parent
        except (ValueError, OSError, RuntimeError):
            folder = Path.cwd()

        def selected(path: Path | None) -> None:
            if path is not None:
                if self.video is not None:
                    self._reset_review()
                    self._set_busy(False)
                self._show("split", focus=False)
                field.value = str(path)
                field.cursor_position = len(field.value)
            if self.view == "split" and self.video is None:
                field.focus()

        self.push_screen(FilePicker(folder), selected)

    def action_safe_quit(self) -> None:
        if self.busy or (isinstance(self.screen, ClipExports) and self.screen.running):
            self.notify("Use Stop or wait for the active operation to finish.", severity="warning")
        else:
            self.exit()

    @work(exit_on_error=False)
    async def _preview(self, job: Job) -> None:
        message = ""
        plan: dict[str, Any] = {}
        self._state("Reading video metadata…")

        async def read(process: asyncio.subprocess.Process) -> None:
            nonlocal message, plan
            self._track_process(process)
            stdout, stderr = await process.communicate()
            message = stderr[-_STDERR_LIMIT:].decode(errors="replace").strip()
            if process.returncode == ExitCode.SUCCESS.value:
                plan = json.loads(stdout)

        try:
            code = await _run_cli(job.args(preview=True), read)
            if self.stop_timed_out:
                self._state("Preview stopped after the process timed out.")
            elif self.interrupt_requested:
                self._state("Preview stopped.")
            elif code == ExitCode.SUCCESS.value:
                self.query_one("#plan", Static).update(preview_text(plan))
                self.plan = plan
                self._stage(1)
                self._show_media(job.source, job.output)
                self._draw_timeline()
                self.previewed = job
                self._state("Preview ready. No clips were created.")
            else:
                self.query_one("#plan", Static).update("Preview unavailable.")
                self._state(f"Preview failed (exit {code}). See the log.")
            if message:
                self._write_log(message)
        except (OSError, ValueError, KeyError, TypeError) as error:
            self.query_one("#plan", Static).update("Preview unavailable.")
            self._state("Could not read the preview. See the log.")
            self._write_log(str(error))
        finally:
            self._finish_cli()

    def _counts(self) -> None:
        self.query_one("#counts", Static).update(
            f"{self.completed}/{self.total or '—'} done · {self.review} to review"
            f" · {self.failed} failed"
            if self.video is not None
            else ""
        )

    def _advance(self, progress: float | None) -> None:
        bar = self.query_one("#progress", ProgressBar)
        bar.display = progress is not None
        if progress is not None:
            bar.update(total=100, progress=max(0, min(100, progress)))

    def _live(self, text: str) -> None:
        self.query_one("#live-meta", Static).update(text)

    def _video_progress(self, index: int | None = None, percent: float | None = None) -> None:
        video = self.video
        if video is None or not self.total:
            return
        counted = self.completed + self.review + self.failed
        video.overall = min(100.0, 100 * (counted + (percent or 0) / 100) / self.total)
        if self.videos.get(video.source) is video:
            self._queue(video)
            if self.view == "batch" and (self.selected_video or video) is video:
                self.query_one("#batch-detail", Static).update(
                    f"{video.source.name} · {video.state}"
                )
        if index is not None:
            self._update_clip(video, index)
        self._advance(video.overall)

    def _event(self, event: dict[str, Any]) -> None:
        kind = event["event"]
        if kind == "batch_input":
            if self.video is not None and self.video.state.startswith("●"):
                self.video.state = "△ No completion update"
                self._queue(self.video)
            self.total = self.completed = self.review = self.failed = 0
            self.active_job_id = None
            source = Path(event["input"])
            self.video = self.videos[source]
            self.video.output = Path(event["output"])
            self.video.state = "● Probing"
            self.recorded_job = None
            self._show_media(source, self.video.output)
            self._sync_job()
            self._queue(self.video)
            self._clip_table("live-clips", self.video)
            if self.view == "batch":
                self._batch_details()
            self._advance(None)
            self._live("")
            self._counts()
            self._state(f"Probing video {event['index']}/{event['total_inputs']} · {source.name}")
            self._write_log(f"{source.name} → {self.video.output}")
            return
        if kind == "batch_end":
            self.batch_result = (int(event["completed_jobs"]), int(event["issues"]))
            for issue in event["rejected"]:
                self._write_log(str(issue))
                for path in sorted(self.videos, key=lambda path: -len(str(path))):
                    prefix = f"{path}: "
                    if str(issue).startswith(prefix):
                        rejected = self.videos[path]
                        rejected.state = "✗ Rejected"
                        rejected.diagnostic = str(issue).removeprefix(prefix)
                        self._queue(rejected)
                        break
            if self.view == "batch":
                self._batch_details()
            return

        video = self.video
        if video is None:
            return
        if kind == "job_started":
            self.active_job_id = video.job_id = int(event["job_id"])
            self.recorded_job = (video.job_id, video.source, video.output)
            self._write_log(f"Job #{video.job_id} started")
            self._set_busy(True)
        elif kind == "verify_clip":
            self._advance(100 * event["position"] / max(1, event["total"]))
            self._state(
                f"Checking clip {event['index']} · {event['position'] + 1}/{event['total']}"
            )
        elif kind == "verify_result":
            self._advance(100 * event["position"] / max(1, event["total"]))
            self.checks[int(event["index"])] = event["issues"]
            notes = "; ".join(event["issues"])
            self._write_log(f"Verify clip {event['index']}: {notes or 'records agree'}")
        elif kind == "start":
            self.total = video.total = int(event["total_clips"])
            video.state = "● Encoding"
            for index in range(1, self.total + 1):
                video.clips.setdefault(index, ClipRow())
            self._clip_table("live-clips", video)
            if self.view == "batch":
                self._batch_details()
            self._counts()
            self._video_progress()
        elif kind in {"clip_start", "clip_phase", "progress", "clip_done"}:
            self._clip_event(video, kind, event)
        elif kind == "end":
            self.total = video.total = int(event["total_clips"])
            self.completed = int(event["completed"])
            self.review = int(event["review"])
            self.failed = int(event["failed"])
            self.saw_end = True
            manifest = self._refresh_record(video)
            self.last_job_state = event.get("state") or (
                str(manifest["state"]) if manifest.get("state") else None
            )
            video.state = {
                "COMPLETED": "✓ Done",
                "COMPLETED_WITH_ISSUES": "△ Issues",
                "FAILED": "✗ Failed",
                "INTERRUPTED": "○ Interrupted",
                "PAUSED": "○ Paused",
                "CANCELLED": "○ Cancelled",
            }.get(self.last_job_state or "", "△ No completion update")
            self._counts()
            self._video_progress()
            self._clip_table("live-clips", video)
            if self.view == "batch":
                self._batch_details()

    def _clip_event(self, video: VideoRun, kind: str, event: dict[str, Any]) -> None:
        index = int(event["index"])
        row = video.clips.setdefault(index, ClipRow())
        percent = event.get("percent")
        if kind == "clip_start":
            if row.state == "△ Needs review":
                self.review = max(0, self.review - 1)
            elif row.state.startswith("✗"):
                self.failed = max(0, self.failed - 1)
            row.state = "● Preparing"
            row.percent = None
            row.error = ""
            self._state(f"Preparing clip {index}/{self.total}…")
            self._live(f"Clip {index}/{self.total}")
            self._write_log(f"Preparing clip {index}/{self.total}")
        elif kind == "clip_phase":
            phase = {
                "analysis": "Two-pass analysis",
                "encoding": "Encoding",
                "verifying": "Checking size and streams",
                "quality": "Checking quality",
                "publishing": "Saving clip",
            }.get(event["phase"], str(event["phase"]))
            row.state = f"● {phase}"
            row.percent = None
            self._live(f"{phase} · clip {index}/{self.total}")
            self._state(f"{phase} · clip {index}/{self.total} · attempt {event['attempt']}")
        elif kind == "progress" and isinstance(percent, (float, int)) and math.isfinite(percent):
            row.percent = max(0.0, min(100.0, percent))
            speed, eta = event.get("speed"), event.get("eta_seconds")
            metrics = [f"Clip {index}/{self.total} · {row.percent:.0f}%"]
            if isinstance(speed, (float, int)) and math.isfinite(speed) and speed > 0:
                metrics.append(f"speed {speed:g}x")
            if isinstance(eta, (float, int)) and math.isfinite(eta) and eta >= 0:
                metrics.append(f"ETA {eta:g}s")
            self._live(" · ".join(metrics))
        elif kind == "clip_done":
            state = event["state"]
            self.completed += state == "COMPLETED"
            self.review += state == "NEEDS_REVIEW"
            self.failed += state not in {"COMPLETED", "NEEDS_REVIEW", "CANCELLED", "SKIPPED"}
            row.state = _clip_state(state)
            row.percent = 100.0 if state in {"COMPLETED", "NEEDS_REVIEW"} else None
            row.size = event.get("size_bytes") or None
            row.published = state in {"COMPLETED", "NEEDS_REVIEW"}
            row.error = event.get("error") or ""
            self._write_log(
                f"Clip {index}: {row.state} · {_size(row.size)}"
                + (f" · {row.error}" if row.error else "")
            )
            self._counts()
        self._video_progress(index, row.percent if kind == "progress" else None)

    def _track_process(self, process: asyncio.subprocess.Process) -> None:
        self.active_process = process
        if self.interrupt_requested and process.returncode is None:
            self._interrupt_cli(process)

    @work(exit_on_error=False)
    async def _run(self, job: Job, command: str, args: tuple[str, ...]) -> None:
        self.run_command = command
        if command != "report":
            self.total = self.completed = self.review = self.failed = 0
            self.saw_end = False
            self.last_job_state = None
            self.batch_result = None
            self.checks.clear()
            self.verdict = "Deep verification has not run."
            self._advance(None)
            self._live("Waiting for progress…")
            self.video = VideoRun(job.source, job.output)
            if command == "batch":
                self.videos = {path: VideoRun(path, job.output) for path in job.batch}
                self.batch_root = job.output
                self.selected_video = None
                self.video = self.videos[job.source]
                self._queue()
            if command == "split" and self.plan is not None:
                for index, clip in enumerate(self.plan["boundaries"], 1):
                    self.video.clips[index] = ClipRow(
                        start_us=clip["start_us"], duration_us=clip["end_us"] - clip["start_us"]
                    )
            if command in {"resume", "retry", "verify"}:
                self._refresh_record(self.video)
            if command in {"split", "batch"}:
                self.recorded_job = None
            self._clip_table("live-clips", self.video)
            self._counts()
            self._show_media(job.source, job.output)
            self._stage(3 if command == "verify" else 2)
            self._set_busy(True)
            if command == "verify":
                self.verdict = "● Deep verification running"
                self._live("Checking published files · size, digest and decode")
                self._render_verification()
        self._state(f"Starting {command}…")
        self._write_log(f"{command.title()} · output: {job.output}")
        export: Path | None = None
        keep_export = False

        async def read(process: asyncio.subprocess.Process) -> None:
            self._track_process(process)
            stdout, stderr = process.stdout, process.stderr
            assert stdout is not None and stderr is not None

            async def lines(stream: asyncio.StreamReader, *, parse: bool) -> None:
                async for raw in stream:
                    line = raw.decode(errors="replace").strip()
                    if not line:
                        continue
                    if parse and line.startswith("{"):
                        try:
                            event = json.loads(line)
                            if isinstance(event, dict) and "event" in event:
                                if not self.interrupt_requested or event["event"] in {
                                    "job_started",
                                    "end",
                                    "batch_end",
                                    "clip_done",
                                }:
                                    self._event(event)
                                continue
                        except (KeyError, TypeError, ValueError):
                            pass
                    self._write_log(line[:_STDERR_LIMIT])

            async with asyncio.TaskGroup() as streams:
                streams.create_task(lines(stdout, parse=True))
                streams.create_task(lines(stderr, parse=False))

        try:
            if command == "report":
                fd, name = mkstemp(prefix="report-redacted-", suffix=".json", dir=job.output)
                os.close(fd)
                export = Path(name)
                args = (*args, "--export", str(export))
            code = await _run_cli(args, read)
            if command == "verify":
                self._finish_verification(code)
            elif self.stop_timed_out:
                self._live("○ Stopped")
                self._state("Process timed out and was stopped. Open Jobs to resume a saved job.")
            elif code in (ExitCode.INTERRUPTED.value, -signal.SIGINT):
                self._live("○ Stopped")
                if self.video is not None and self.run_command == "batch":
                    self.video.state = "○ Interrupted"
                    self._queue(self.video)
                    if self.view == "batch":
                        self._batch_details()
                self._state("Interrupted. Open Jobs to resume a saved job, if one was created.")
            elif self.last_job_state == "PAUSED":
                self._live("Paused")
                self._state("Paused after the active clip. Press Resume to continue.")
            elif command == "batch" and self.batch_result is not None:
                completed, issues = self.batch_result
                self._state(f"Batch finished: {completed} videos done · {issues} issue(s)")
                self._live("Batch summary")
            elif code == ExitCode.COMPLETED_WITH_ISSUES.value:
                self._state(f"{command.title()} finished with issues. Check the log.")
                self._live("Finished with issues")
            elif code == ExitCode.SUCCESS.value:
                if command == "split" and self.saw_end:
                    self._state(f"Done: {self.completed} clips · {job.output}")
                    self._live("✓ Split complete")
                    self._stage(3)
                elif command == "report":
                    keep_export = True
                    self._state(f"Redacted job report saved to {export}")
                elif command == "split":
                    self._state("Encoding ended without a completion update. Check the log.")
                else:
                    self._state(f"{command.title()} finished. See the log.")
                    if command in {"resume", "retry"}:
                        self._live("✓ Split complete")
                        self._stage(3)
            else:
                self._live("Failed")
                self._state(f"{command.title()} failed (exit {code}). See the log.")
        except (OSError, ExceptionGroup, TimeoutError, KeyError, ValueError) as error:
            if command == "verify":
                self.verdict = "✗ Deep verification unavailable"
                self._render_verification()
            self._state(f"Could not run {command}. See the log.")
            self._write_log(str(error))
        finally:
            if export is not None and not keep_export:
                with suppress(OSError):
                    export.unlink(missing_ok=True)
            self._finish_cli()

    def _finish_verification(self, code: int) -> None:
        video = self.video
        if video is not None:
            self._refresh_record(video)
        published = {i for i, row in video.clips.items() if row.published} if video else set()
        passed = (
            code == ExitCode.SUCCESS.value
            and not self.interrupt_requested
            and bool(published)
            and all(self.checks.get(i) == [] for i in published)
        )
        if passed:
            self.verdict = "✓ Deep Verify Passed"
            self._stage(3, passed=True)
            self._state("Verify finished.")
        elif self.interrupt_requested or code in (ExitCode.INTERRUPTED.value, -signal.SIGINT):
            self.verdict = "○ Deep verification interrupted"
            self._state("Verification stopped.")
        elif code == ExitCode.SUCCESS.value:
            self.verdict = "○ Verification finished · no published output checks confirmed"
            self._state("Verify finished. See the live activity for details.")
        else:
            self.verdict = (
                "✗ Deep verification found issues"
                if self.checks
                else ("✗ Deep verification unavailable")
            )
            self._state(f"Verify failed (exit {code}). See the live activity.")
        self._render_verification()
