"""Clip selection and animated exports."""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path
from typing import Any, ClassVar

from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Label, RichLog, SelectionList, Static

from clipforge.core.errors import ClipForgeError
from clipforge.encoding.exports import (
    GIF_DEFAULT_MAX_MIB,
    GIF_WIDTH,
    STICKER_QUALITY_FLOOR,
    export_batch,
    gif_size_limit,
    load_clips,
    read_results,
    result_text,
    sticker_supported,
    validate_range,
)
from clipforge.probe.ffprobe import LOCAL_MEDIA_OPTIONS
from clipforge.storage.manifest import read_manifest


class ClipExports(ModalScreen[None]):
    BINDINGS: ClassVar[list[Binding | tuple[str, str] | tuple[str, str, str]]] = [
        Binding("ctrl+x", "stop_export", "Stop export")
    ]
    CSS = """
    ClipExports { align: center middle; background: $background 70%; }
    #exports-panel { width: 96%; height: 95%; padding: 1; border: round $accent; }
    #clip-selection { height: 10; }
    #export-log { height: 10; }
    #export-settings { height: auto; }
    #export-settings > Vertical { height: auto; width: 1fr; }
    .export-buttons { height: auto; layout: grid; grid-size: 2; grid-columns: 1fr 1fr; }
    .export-buttons Button { width: 100%; min-width: 0; }
    """

    def __init__(self, folder: Path) -> None:
        super().__init__()
        self.folder = folder.resolve()
        self.rows: list[dict[str, Any]] = []
        self.mode = "gif"
        self.source_mode = "saved"
        self.original_path: str | None = None
        self.policy = "keep"
        self.supported = False
        self.running = False
        self.stop = threading.Event()
        self.pending: list[dict[str, Any]] | None = None

    def compose(self) -> ComposeResult:
        with VerticalScroll(id="exports-panel"):
            yield Label("Saved clips · select with Space · ranges are relative to each clip")
            yield SelectionList[int](id="clip-selection")
            with Horizontal(classes="export-buttons"):
                yield Button("Format: GIF", id="export-mode")
                yield Button("Existing: keep", id="export-policy")
                yield Button("Source: Saved clip", id="export-source")
                yield Button("Preview saved clip", id="export-preview")
                yield Button("Preview first frame", id="export-frame")
            yield Label("Start seconds / End seconds (blank = full clip)")
            yield Input("0", id="export-start")
            yield Input(placeholder="Full clip", id="export-end")
            with Horizontal(id="export-settings"):
                with Vertical():
                    yield Label("GIF max width (64-1920)")
                    yield Input(str(GIF_WIDTH), id="export-width", type="integer")
                with Vertical():
                    yield Label("GIF max MiB (0=HQ)")
                    yield Input(str(GIF_DEFAULT_MAX_MIB), id="export-gif-mib", type="integer")
                with Vertical():
                    yield Label("Sticker quality floor (1-90)")
                    yield Input(str(STICKER_QUALITY_FLOOR), id="export-floor", type="integer")
            yield Static("Loading clips…", id="export-status", markup=False)
            with Horizontal(classes="export-buttons"):
                yield Button("Review conversion", id="export-run", variant="primary")
                yield Button("Retry unsuccessful", id="export-retry")
                yield Button("Stop", id="export-stop", disabled=True)
                yield Button("Close", id="export-close")
            yield RichLog(id="export-log", wrap=True, markup=False)

    def on_mount(self) -> None:
        self.load()

    @work(exclusive=True)
    async def load(self) -> None:
        try:
            self.rows = await asyncio.to_thread(load_clips, self.folder)
            manifest = await asyncio.to_thread(read_manifest, self.folder) or {}
            original = manifest.get("input_path")
            self.original_path = original if isinstance(original, str) else None
            self.supported = await asyncio.to_thread(sticker_supported)
            selection = self.query_one("#clip-selection", SelectionList)
            for row in self.rows:
                start = row["start_us"] / 1e6
                duration = row["duration_us"] / 1e6
                selection.add_option(
                    (
                        f"#{row['index']} · {start:.2f}-{start + duration:.2f}s · "
                        f"{duration:.2f}s · {row['availability']}",
                        row["index"],
                        False,
                    )
                )
            for record in (await asyncio.to_thread(read_results, self.folder)).values():
                self.query_one(RichLog).write(result_text(record))
            self.status(
                "Choose clips and format."
                if self.supported
                else "GIF available. Sticker disabled: FFmpeg libwebp_anim unavailable."
            )
        except Exception as error:
            self.status(str(error))

    def status(self, message: str) -> None:
        self.query_one("#export-status", Static).update(message)

    def busy(self, value: bool) -> None:
        self.running = value
        for button in self.query(Button):
            button.disabled = value
        self.query_one("#export-stop", Button).disabled = not value
        for field in self.query(Input):
            field.disabled = value
        self.query_one(SelectionList).disabled = value

    def requests(self) -> list[dict[str, Any]]:
        selected = self.query_one(SelectionList).selected
        if not selected:
            raise ValueError("Select at least one clip.")
        start = float(self.query_one("#export-start", Input).value)
        raw_end = self.query_one("#export-end", Input).value.strip()
        width = GIF_WIDTH
        gif_max_mib = GIF_DEFAULT_MAX_MIB
        if self.mode != "sticker":
            width = int(self.query_one("#export-width", Input).value)
            gif_max_mib = int(self.query_one("#export-gif-mib", Input).value)
            gif_size_limit(gif_max_mib)
        if not 64 <= width <= 1920:
            raise ValueError("GIF width must be 64-1920")
        floor = STICKER_QUALITY_FLOOR
        if self.mode != "gif":
            floor = int(self.query_one("#export-floor", Input).value)
        if not 1 <= floor <= 90:
            raise ValueError("Sticker quality floor must be 1-90")
        result = []
        for row in self.rows:
            if row["index"] not in selected:
                continue
            if row["availability"] != "Available":
                raise ValueError(f"Clip {row['index']}: {row['availability']}")
            duration = row["duration_us"] / 1e6
            end = float(raw_end) if raw_end else duration
            for kind in ("gif", "sticker") if self.mode == "both" else (self.mode,):
                validate_range(duration, start, end, kind)
                result.append(
                    dict(
                        index=row["index"],
                        kind=kind,
                        start=start,
                        end=end,
                        width=width,
                        policy=self.policy,
                        source_mode=self.source_mode,
                        **(
                            {"source_path": self.original_path}
                            if self.source_mode == "original"
                            else {}
                        ),
                        **(
                            {"quality_floor": floor}
                            if kind == "sticker"
                            else {"gif_max_mib": gif_max_mib}
                        ),
                    )
                )
        return result

    @on(Input.Changed)
    @on(SelectionList.SelectedChanged)
    def changed(self) -> None:
        self.pending = None
        self.query_one("#export-run", Button).label = "Review conversion"
        self.query_one("#export-retry", Button).label = "Retry unsuccessful"

    def review(self, requests: list[dict[str, Any]], button: Button, label: str) -> None:
        self.changed()
        self.pending = requests
        ranges = [
            f"#{r['index']} {r['kind']} {r['start']} to {r['end']}s · "
            f"{r.get('policy', 'keep')} · "
            + (
                f"Max {r.get('gif_max_mib', GIF_DEFAULT_MAX_MIB) or 256} MiB · "
                if r["kind"] == "gif"
                else ""
            )
            + (
                f"Original (HQ) · {self.original_path}"
                if r.get("source_mode") == "original"
                else "Saved clip"
            )
            for r in requests
        ]
        self.status("\n".join(["Review these ranges", *ranges]))
        button.label = label

    @on(Button.Pressed)
    async def pressed(self, event: Button.Pressed) -> None:
        event.stop()
        name = event.button.id
        if name == "export-stop":
            self.action_stop_export()
            return
        if self.running:
            return
        try:
            if name == "export-close":
                self.dismiss(None)
            elif name == "export-mode":
                modes = ["gif", "sticker", "both"] if self.supported else ["gif"]
                self.mode = modes[(modes.index(self.mode) + 1) % len(modes)]
                label = {"gif": "GIF", "sticker": "WhatsApp Sticker", "both": "Both"}
                event.button.label = label[self.mode]
                self.changed()
            elif name == "export-source":
                if self.source_mode == "saved":
                    if not self.original_path:
                        raise ValueError("Original source is not recorded for this job.")
                    self.source_mode = "original"
                    event.button.label = "Source: Original (HQ)"
                    self.status(f"Will check original source: {self.original_path}")
                else:
                    self.source_mode = "saved"
                    event.button.label = "Source: Saved clip"
                    self.status("Will export from the verified saved clip.")
                self.changed()
            elif name == "export-policy":
                policies = ["keep", "replace", "copy"]
                self.policy = policies[(policies.index(self.policy) + 1) % 3]
                event.button.label = f"Existing: {self.policy}"
                self.changed()
            elif name in {"export-preview", "export-frame"}:
                selected = self.query_one(SelectionList).selected
                if len(selected) != 1:
                    raise ValueError("Select exactly one clip to preview.")
                self.preview(selected[0], name == "export-frame")
            elif name == "export-retry":
                records = await asyncio.to_thread(read_results, self.folder)
                requests = [v for v in records.values() if v.get("state") != "complete"]
                if not requests:
                    raise ValueError("No unsuccessful exports to retry.")
                for request in requests:
                    if request.get("source_mode") == "original":
                        if (
                            not self.original_path
                            or request.get("source_path", self.original_path) != self.original_path
                        ):
                            raise ValueError("Recorded original changed. Review a new export.")
                        request["source_path"] = self.original_path
                needs_review = any(
                    r.get("source_mode") == "original" or r.get("policy") == "replace"
                    for r in requests
                )
                if not needs_review or requests == self.pending:
                    self.start(requests)
                else:
                    self.review(requests, event.button, "Confirm retry")
            elif name == "export-run":
                requests = self.requests()
                if requests == self.pending:
                    self.start(requests)
                else:
                    self.review(requests, event.button, "Confirm conversion")
        except (ClipForgeError, ValueError, OSError, KeyError, TypeError) as error:
            self.status(str(error))

    @work(exclusive=True, group="preview", exit_on_error=False)
    async def preview(self, index: int, first_frame: bool) -> None:
        process = None
        try:
            rows = await asyncio.to_thread(load_clips, self.folder, index)
            row = rows[0]
            if row["availability"] != "Available":
                raise ValueError(row["availability"])
            start = float(self.query_one("#export-start", Input).value)
            validate_range(row["duration_us"] / 1e6, start, row["duration_us"] / 1e6, "gif")
            args = ["ffplay", "-loglevel", "error", "-ss", f"{start:.6f}"]
            args += ["-an", "-vf", "select=eq(n\\,0)"] if first_frame else ["-autoexit"]
            process = await asyncio.create_subprocess_exec(
                *args, *LOCAL_MEDIA_OPTIONS, str(row["file"])
            )
            if await process.wait():
                self.status(
                    "Preview failed. Check that ffplay and a graphical display are available."
                )
        except (ValueError, OSError, IndexError) as error:
            self.status(str(error))
        finally:
            if process is not None and process.returncode is None:
                process.terminate()
                try:
                    await asyncio.wait_for(process.wait(), 3)
                except TimeoutError:
                    process.kill()
                    await process.wait()

    def start(self, requests: list[dict[str, Any]]) -> None:
        self.stop.clear()
        self.changed()
        self.busy(True)
        self.status("Converting selected clips…")
        self.convert(requests)

    def action_stop_export(self) -> None:
        if self.running:
            self.stop.set()
            self.status("Stopping… completed exports are retained.")

    @work(exit_on_error=False)
    async def convert(self, requests: list[dict[str, Any]]) -> None:
        loop = asyncio.get_running_loop()
        log = self.query_one(RichLog)

        def report(message: str) -> None:
            loop.call_soon_threadsafe(log.write, message)

        try:
            await asyncio.to_thread(export_batch, self.folder, requests, self.stop, report)
            self.status(
                "Stopped."
                if self.stop.is_set()
                else "Finished. Results below; Retry runs unsuccessful exports."
            )
        except Exception as error:
            self.status(str(error))
        finally:
            self.busy(False)

    def key_escape(self) -> None:
        if self.running:
            self.action_stop_export()
        else:
            self.dismiss(None)

    def on_unmount(self) -> None:
        self.stop.set()
