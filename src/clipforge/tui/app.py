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
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar

import psutil  # type: ignore[import-untyped]
from textual import on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.events import Resize
from textual.widgets import Button, Footer, Header, Input, Label, ProgressBar, RichLog, Static

from clipforge import __version__
from clipforge.cli.exit_codes import ExitCode
from clipforge.tui.exports import ClipExports
from clipforge.tui.files import FilePicker, VideoInput, source_path
from clipforge.tui.history import JobHistory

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


def _preview_text(plan: dict[str, Any]) -> str:
    clips = plan["boundaries"]
    limit = 6
    lines = [
        f"{plan['clip_count']} planned clips · {plan['total_duration_seconds']:.1f}s total",
        f"Estimated output: {plan['estimated_total_bytes'] / (1024**2):.2f} MiB",
        f"Feasibility: {plan['feasibility']['verdict']} · {plan['feasibility']['meaning']}",
    ]
    lines.extend(
        f"  {number:>3}  {clip['start_seconds']:.2f}s → {clip['end_seconds']:.2f}s"
        for number, clip in enumerate(clips[:limit], start=1)
    )
    if len(clips) > limit:
        lines.append(f"  … and {len(clips) - limit} more")
    return "\n".join(lines)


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
    CSS = """
    #workspace { padding: 0 2; height: 1fr; }
    #monitor { padding: 0 2; height: auto; border-top: solid $accent; }
    .field { color: $text-muted; margin-top: 1; }
    #actions { height: auto; margin: 1 0; }
    #actions Button, #tools Button { margin-right: 1; min-width: 9; }
    #tools { height: auto; }
    .compact #actions, .compact #tools {
        layout: grid;
        grid-size: 2;
        grid-columns: 1fr 1fr;
        grid-rows: 3;
        grid-gutter: 0 1;
    }
    .compact #actions Button, .compact #tools Button { width: 100%; min-width: 0; margin: 0; }
    #batch-actions { height: auto; }
    #batch-actions Button { margin-right: 1; }
    #batch-label { height: 1; color: $text-muted; }
    #live-meta { height: 1; color: $text-muted; }
    #source-row { height: auto; }
    #source { width: 1fr; }
    #browse { margin-left: 1; }
    #plan { padding: 0 1; border: round $accent; height: auto; }
    #counts, #state { height: auto; }
    #log { height: 5; border: round $surface-lighten-2; }
    """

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

    def compose(self) -> ComposeResult:
        yield Header()
        with VerticalScroll(id="workspace"):
            yield Label("VIDEO FILE · drop or paste paths here, or browse", classes="field")
            with Horizontal(id="source-row"):
                yield VideoInput(
                    str(self.initial_source or ""), placeholder="/path/to/video.mp4", id="source"
                )
                yield Button("Browse", id="browse")
            with Horizontal(id="batch-actions"):
                yield Button("Add to batch", id="add")
                yield Button("Clear batch", id="clear", disabled=True)
            yield Static("Single video mode", id="batch-label", markup=False)
            yield Label("OUTPUT FOLDER · optional (batch uses this as a root)", classes="field")
            yield Input(placeholder="Optional output folder", id="output")
            yield Label("SECONDS PER CLIP · blank uses your ClipForge config", classes="field")
            yield Input(placeholder="Optional, e.g. 10", id="duration")
            with Horizontal(id="actions"):
                yield Button("Preview split", variant="primary", id="preview")
                yield Button("Start split", variant="success", id="start", disabled=True)
                yield Button("Pause", id="pause", disabled=True)
                yield Button("Stop", variant="error", id="stop", disabled=True)
            with Horizontal(id="tools"):
                yield Button("Jobs", id="history")
                yield Button("GIF / Stickers", id="exports")
                yield Button("Resume", id="resume")
                yield Button("Retry", id="retry")
                yield Button("Verify", id="verify")
                yield Button("Report", id="report")
            yield Static("Choose a video path and preview its split.", id="plan", markup=False)
        with Vertical(id="monitor"):
            yield Static("No active split", id="counts", markup=False)
            yield Static("Live progress · waiting", id="live-meta", markup=False)
            yield ProgressBar(total=100, show_eta=False, id="progress")
            yield Static("Ready", id="state", markup=False)
            yield RichLog(id="log", max_lines=100, wrap=True, markup=False)
        yield Footer()

    def on_mount(self) -> None:
        self.query_one("#source", Input).focus()
        missing = [tool for tool in ("ffmpeg", "ffprobe") if shutil.which(tool) is None]
        if missing:
            self._state(f"Missing {', '.join(missing)}. Install FFmpeg and reopen ClipForge.")

    def on_resize(self, event: Resize) -> None:
        self.set_class(event.size.width < 60, "compact")

    def _state(self, text: str) -> None:
        self.query_one("#state", Static).update(text)

    def _write_log(self, text: str) -> None:
        self.query_one("#log", RichLog).write(text)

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
        for field in self.query(Input):
            field.disabled = busy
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
        for name in ("add", "history", "exports", "resume", "retry", "verify", "report"):
            self.query_one(f"#{name}", Button).disabled = busy

    @on(Input.Changed)
    def _field_changed(self) -> None:
        if self.previewed is not None and not self.busy:
            self.previewed = None
            plan = self.query_one("#plan", Static)
            plan.update("Settings changed. Preview again before starting.")
            self.query_one("#start", Button).disabled = True

    def _batch_selection(self, paths: tuple[Path, ...]) -> None:
        if len(paths) > 100:
            self._state("Select up to 100 videos per batch.")
            return
        self.batch = paths
        self.query_one("#batch-label", Static).update(
            f"Batch: {len(paths)} video(s) selected" if paths else "Single video mode"
        )
        self.query_one("#preview", Button).label = "Review batch" if paths else "Preview split"
        self.query_one("#start", Button).label = "Start batch" if paths else "Start split"
        self._field_changed()
        self._set_busy(False)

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
        if command == "stop":
            self.action_interrupt()
            return
        if command == "pause":
            if self.busy and self.active_job_id is not None and not self.pause_requested:
                self.pause_requested = True
                self._set_busy(True)
                self._pause_job(self.active_job_id)
            return
        if self.busy:
            return
        if command == "browse":
            self.action_browse()
            return
        if command == "clear":
            self._batch_selection(())
            return
        if command == "history":
            self._set_busy(True)
            self._history()
            return
        if command == "exports":
            folder = self.query_one("#output", Input).value.strip()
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
        if command == "report" and not self.batch and self.recorded_job is not None:
            job_id, source, output = self.recorded_job
            if self.query_one("#source", Input).value == str(source) and self.query_one(
                "#output", Input
            ).value == str(output):
                self._begin()
                self._run(
                    Job(source, output, None),
                    command,
                    ("report", "--redact", "--job-id", str(job_id)),
                )
                return
        try:
            job = self._job()
        except (ValueError, OSError, RuntimeError) as error:
            self._state(str(error))
            return
        if command == "preview":
            self.previewed = None
            if job.batch:
                listing = "\n".join("  " + str(path) for path in job.batch[:8])
                if len(job.batch) > 8:
                    listing += f"\n  … plus {len(job.batch) - 8} more"
                self.query_one("#plan", Static).update(
                    f"{len(job.batch)} videos selected · output root: {job.output}\n"
                    f"{listing}\nFiles are probed when the batch starts."
                )
                self._state("Batch ready. No clips were created.")
                self.previewed = job
                self._set_busy(False)
            else:
                self.query_one("#plan", Static).update("Planning…")
                self._begin()
                self._preview(job)
        elif command == "start" and job == self.previewed:
            self.previewed = None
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
            self._begin()
            self._run(
                job,
                command,
                (command, *options, "--output", str(job.output), "--", str(job.source)),
            )

    def _begin(self) -> None:
        self.interrupt_requested = False
        self.stop_timed_out = False
        self.pause_requested = False
        self.active_job_id = None
        self._set_busy(True)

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
                    self.recorded_job = item
                    self._batch_selection(())
                    self.query_one("#source", Input).value = str(item[1])
                    self.query_one("#output", Input).value = str(item[2])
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
        if self.busy:
            return
        field = self.query_one("#source", Input)
        try:
            folder = source_path(field.value).parent
        except (ValueError, OSError, RuntimeError):
            folder = Path.cwd()

        def selected(path: Path | None) -> None:
            if path is not None:
                field.value = str(path)
                field.cursor_position = len(field.value)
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
        summary = ""
        self._state("Reading video metadata…")

        async def read(process: asyncio.subprocess.Process) -> None:
            nonlocal message, summary
            self._track_process(process)
            stdout, stderr = await process.communicate()
            message = stderr[-_STDERR_LIMIT:].decode(errors="replace").strip()
            if process.returncode == ExitCode.SUCCESS.value:
                summary = _preview_text(json.loads(stdout))

        try:
            code = await _run_cli(job.args(preview=True), read)
            if self.stop_timed_out:
                self._state("Preview stopped after the process timed out.")
            elif code == ExitCode.SUCCESS.value:
                self.query_one("#plan", Static).update(f"{summary}\nOutput: {job.output}")
                self.previewed = job
                self._state("Preview ready. No clips were created.")
            elif self.interrupt_requested:
                self._state("Preview stopped.")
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
            f"{self.completed}/{self.total} done  ·  {self.review} to review"
            f"  ·  {self.failed} failed"
        )

    def _advance(self, progress: float | None) -> None:
        self.query_one("#progress", ProgressBar).update(total=None if progress is None else 100)
        if progress is not None:
            self.query_one("#progress", ProgressBar).update(progress=max(0, min(100, progress)))

    def _live(self, text: str) -> None:
        self.query_one("#live-meta", Static).update(text)

    def _event(self, event: dict[str, Any]) -> None:
        kind = event.get("event")
        if kind == "job_started":
            self.active_job_id = int(event["job_id"])
            self._write_log(f"Job #{self.active_job_id} started")
            self._set_busy(True)
        elif kind == "batch_input":
            self.total = self.completed = self.review = self.failed = 0
            self._advance(None)
            title = f"Video {event['index']}/{event['total_inputs']}: {Path(event['input']).name}"
            self._state(f"Probing {title}")
            self._write_log(f"{title} → {event['output']}")
        elif kind == "batch_end":
            self.batch_result = (int(event["completed_jobs"]), int(event["issues"]))
            for issue in event["rejected"]:
                self._write_log(str(issue))
        elif kind == "verify_clip":
            self._advance(100 * event["position"] / max(1, event["total"]))
            self._state(
                f"Checking clip {event['index']} · {event['position'] + 1}/{event['total']}"
            )
            self._live("Deep verification · hash and media decode")
        elif kind == "verify_result":
            self._advance(100 * event["position"] / max(1, event["total"]))
            notes = "; ".join(event["issues"])
            self._write_log(f"Verify clip {event['index']}: {notes or 'OK'}")
        elif kind == "start":
            self.total = int(event["total_clips"])
        elif kind == "clip_start":
            self._advance(0)
            self._state(f"Preparing clip {event['index']} of {self.total}…")
        elif kind == "clip_phase":
            phase = {
                "analysis": "Two-pass analysis",
                "encoding": "Encoding",
                "verifying": "Checking size and streams",
                "quality": "Checking quality",
                "publishing": "Saving clip",
            }.get(event["phase"], str(event["phase"]))
            self._state(
                f"{phase} · clip {event['index']}/{self.total} · attempt {event['attempt']}"
            )
            self._live(phase)
            self._advance(0 if event["phase"] in {"encoding", "analysis"} else None)
        elif kind == "progress":
            percent = event.get("percent")
            if isinstance(percent, (float, int)) and math.isfinite(percent):
                self._advance(percent)
                speed, eta = event.get("speed"), event.get("eta_seconds")
                speed_text = f"{speed:g}x" if isinstance(speed, (float, int)) and speed > 0 else "—"
                eta_text = f"{eta:g}s" if isinstance(eta, (float, int)) and eta >= 0 else "—"
                self._live(f"Active clip: {percent:.0f}%  ·  speed {speed_text}  ·  ETA {eta_text}")
        elif kind == "clip_done":
            state = event["state"]
            if state == "COMPLETED":
                self.completed += 1
            elif state == "NEEDS_REVIEW":
                self.review += 1
            else:
                self.failed += 1
            detail = event.get("error")
            size = event.get("size_bytes", 0)
            self._write_log(
                f"Clip {event['index']}: {state} · {size:,} B" + (f" · {detail}" if detail else "")
            )
        elif kind == "end":
            self.total = int(event["total_clips"])
            self.completed = int(event["completed"])
            self.review = int(event["review"])
            self.failed = int(event["failed"])
            self.saw_end = True
            self.last_job_state = event.get("state")
        if kind in {"start", "clip_done", "end", "batch_input"}:
            self._counts()

    def _track_process(self, process: asyncio.subprocess.Process) -> None:
        self.active_process = process
        if self.interrupt_requested and process.returncode is None:
            self._interrupt_cli(process)

    @work(exit_on_error=False)
    async def _run(self, job: Job, command: str, args: tuple[str, ...]) -> None:
        self.total = self.completed = self.review = self.failed = 0
        self.saw_end = False
        self.run_command = command
        self.last_job_state = None
        self.batch_result = None
        self._advance(None)
        self._counts()
        self._live("Waiting for progress…")
        self._state(f"Starting {command}…")
        self._write_log(f"{command.title()} · output: {job.output}")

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
                                if not self.interrupt_requested:
                                    self._event(event)
                                continue
                        except (KeyError, TypeError, ValueError):
                            pass
                    self._write_log(line[:_STDERR_LIMIT])

            async with asyncio.TaskGroup() as streams:
                streams.create_task(lines(stdout, parse=True))
                streams.create_task(lines(stderr, parse=False))

        try:
            code = await _run_cli(args, read)
            if self.stop_timed_out:
                self._advance(0)
                self._live("Stopped")
                self._state("Process timed out and was stopped. Open Jobs to resume a saved job.")
            elif code in (ExitCode.INTERRUPTED.value, -signal.SIGINT):
                self._advance(0)
                self._live("Stopped")
                self._state("Interrupted. Open Jobs to resume a saved job, if one was created.")
            elif self.last_job_state == "PAUSED":
                self._live("Paused")
                self._state("Paused after the active clip. Press Resume to continue.")
                self._advance(0)
            elif command == "batch" and self.batch_result is not None:
                completed, issues = self.batch_result
                self._advance(100 if not issues else 0)
                self._state(f"Batch finished: {completed} videos done · {issues} issue(s)")
                self._live("Batch summary")
            elif code == ExitCode.COMPLETED_WITH_ISSUES.value:
                self._advance(0)
                self._state(f"{command.title()} finished with issues. Check the log.")
                self._live("Finished with issues")
            elif code == ExitCode.SUCCESS.value:
                self._advance(100)
                self._live("Finished")
                if command == "split" and self.saw_end:
                    self._state(f"Done: {self.completed} clips · {job.output}")
                elif command == "report":
                    self._state("Redacted job report is in the live log.")
                elif command == "split":
                    self._state("Encoding ended without a completion update. Check the log.")
                else:
                    self._state(f"{command.title()} finished. See the log.")
            else:
                self._advance(0)
                self._live("Failed")
                self._state(f"{command.title()} failed (exit {code}). See the log.")
        except (OSError, ExceptionGroup, TimeoutError, KeyError, ValueError) as error:
            self._advance(0)
            self._state(f"Could not run {command}. See the log.")
            self._write_log(str(error))
        finally:
            self._finish_cli()
