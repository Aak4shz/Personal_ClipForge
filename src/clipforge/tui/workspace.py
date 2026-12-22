"""Layout and presentation for the ClipForge workspace."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import Button, DataTable, Footer, Header, Input, ProgressBar, RichLog, Static

from clipforge.tui.files import VideoInput
from clipforge.utils.timeutil import format_microseconds

LAVENDER = "#c7b5ff"
CYAN = "#66daef"
MINT = "#7be3ba"
MUTED = "#9caac1"
RED = "#ff9da9"


def timecode(us: int) -> str:
    return format_microseconds(us).rstrip("0").rstrip(".").removeprefix("00:")


WORKSPACE_CSS = """
Screen { background: #0e131e; color: #e4ebf7; }
Header, Footer { background: #151d2c; }
#body { height: 1fr; padding: 1; }
#sidebar {
    width: 23; height: 1fr; margin-right: 1; padding: 1;
    border: round #334258; background: #121a29;
}
#sidebar Button {
    width: 100%; min-width: 0; height: 2; margin: 0; border: none;
    background: #121a29; content-align: left middle; text-style: none;
}
#sidebar .selected, #compact-nav .selected { color: #c7b5ff; text-style: bold; }
#workspace { width: 1fr; height: 1fr; padding-right: 1; scrollbar-size: 1 1; }
#workspace, #workspace DataTable, #log {
    scrollbar-color: #415673; scrollbar-background: #151d2c;
}
#stage { height: auto; min-height: 1; margin-bottom: 1; }
#compact-nav { display: none; }
.panel { height: auto; padding: 0 1 1 1; border: round #334258; background: #151d2c; }
.panel Static { height: auto; }
.heading { color: #c7b5ff; text-style: bold; }
.muted, .field { color: #9caac1; }
#sidebar-info { margin-top: 1; height: auto; color: #9caac1; }
#new-split { display: none; }
.verification-view #new-split { display: block; }
#drop { height: auto; padding: 0 1; border: dashed #aa98eb; background: #201e34; }
#drop-title {
    width: 100%; height: 1; border: none; background: #201e34;
    text-align: center; color: #c7b5ff; text-style: bold;
}
#source-row, #settings { height: auto; }
#source { width: 1fr; }
#browse { margin-left: 1; }
#settings > Vertical { width: 1fr; height: auto; }
#duration-field { margin-left: 1; max-width: 24; }
#actions, #batch-actions, #tools { height: auto; }
.buttons Button { margin-right: 1; min-width: 0; padding: 0 1; }
Button.-primary, Button.-success {
    background: #b7a4f4; color: #161326; border: tall #b7a4f4;
}
Button.-error { background: #261e2c; color: #ff9da9; border: tall #824c61; }
Button:focus { text-style: bold reverse; }
#monitor { display: none; height: auto; }
.has-run #monitor { display: block; }
#progress { width: 1fr; }
#progress Bar { width: 1fr; }
#progress Bar > .bar--bar { color: #66daef; background: #334258; }
#live-meta { color: #66daef; }
#batch-scope, #verification-job { margin-bottom: 1; }
#log { height: 8; }
#details { height: auto; }
#details > Vertical { width: 1fr; }
#activity { margin-left: 1; }
#live-clips, #verified-outputs, #batch-clips { height: auto; max-height: 13; }
#video-queue { height: auto; max-height: 12; }
DataTable { background: #151d2c; }
DataTable > .datatable--header { background: #242f43; color: #c7b5ff; }
#batch-panel, #verify-panel, #live-panel, #batch-detail-panel, #action-job-id { display: none; }
.batch-view #batch-panel, .verification-view #verify-panel,
.split-view.has-run #live-panel, .batch-view #batch-detail-panel,
.has-job #action-job-id { display: block; }
.batch-view #review-panel, .batch-view #selected-panel,
.verification-view #selected-panel, .verification-view #review-panel,
.batch-view #drop, .verification-view #drop,
.has-run #drop, .has-run #settings, .has-run #batch-actions, .has-run #batch-label,
.has-run #review-panel, .has-run #preview, .has-run #start,
.batch-view #actions, .verification-view #actions { display: none; }
.batch-view.running #actions, .verification-view.running #actions { display: block; }
.batch-view #preview, .batch-view #start, .batch-view #pause { display: none; }
.verification-view #preview, .verification-view #start, .verification-view #pause { display: none; }
.verification-view #monitor { display: none; }
.verification-view.running.has-run #monitor { display: block; }
.compact #body { padding: 0; }
.compact #workspace { padding: 0 1; }
.compact #sidebar { display: none; }
.compact #compact-nav { display: block; height: auto; }
.compact #compact-nav Button { width: 1fr; min-width: 0; padding: 0; }
.compact #details, .compact #settings { layout: vertical; }
.compact #details > Vertical, .compact #settings > Vertical { width: 100%; }
.compact #duration-field { margin: 0; max-width: 100%; }
.compact #activity { margin: 0; }
.compact .buttons {
    layout: grid; grid-size: 2; grid-columns: 1fr 1fr; grid-rows: 3;
}
.compact .buttons Button { width: 100%; margin: 0; }
"""


def compose_workspace(source: Path | None) -> ComposeResult:
    yield Header()
    with Horizontal(id="body"):
        with VerticalScroll(id="sidebar"):
            yield Static("WORKSPACE", classes="heading")
            yield Button("New split", id="new-view", classes="selected")
            yield Button("Batch queue", id="batch-view")
            yield Button("Verification", id="verification-view")
            yield Button("Jobs & history", id="history-view")
            yield Button("Reports", id="reports-view")
            yield Button("Settings", id="settings-view")
            yield Static(id="sidebar-info", markup=False)
        with VerticalScroll(id="workspace", classes="split-view"):
            with Horizontal(id="compact-nav"):
                yield Button("Split", id="nav-split", classes="selected")
                yield Button("Batch", id="nav-batch")
                yield Button("Verify", id="nav-verify")
            yield Static(id="stage", markup=False)
            with Vertical(id="drop"):
                yield Button("↓ DROP VIDEOS HERE", id="drop-title")
                with Horizontal(id="source-row"):
                    yield VideoInput(
                        str(source or ""), placeholder="Paste one or more paths", id="source"
                    )
                    yield Button("Browse", id="browse")
            with Vertical(id="selected-panel", classes="panel"):
                yield Static("INPUT / SELECTED VIDEO", id="input-heading", classes="heading")
                yield Static("Choose a video to review", id="media", markup=False)
                yield Static(
                    "WebM · VP9 · 4 MiB limit", id="output-meta", classes="muted", markup=False
                )
                with Horizontal(id="settings"):
                    with Vertical():
                        yield Static("Output folder", classes="field")
                        yield Input(placeholder="Optional", id="output")
                    with Vertical(id="duration-field"):
                        yield Static("Seconds per clip", classes="field")
                        yield Input(placeholder="Config default", id="duration")
                with Horizontal(id="batch-actions", classes="buttons"):
                    yield Button("Add to batch", id="add")
                    yield Button("Clear batch", id="clear", disabled=True)
                yield Static("Single video", id="batch-label", classes="muted", markup=False)
            with Vertical(id="review-panel", classes="panel"):
                yield Static("SPLIT PREVIEW", classes="heading")
                yield Static("Preview the split before starting.", id="plan", markup=False)
                yield Static(id="timeline", markup=False)
            with Vertical(id="batch-panel", classes="panel"):
                yield Static("VIDEO QUEUE", classes="heading")
                yield Static(id="batch-scope", classes="muted", markup=False)
                yield DataTable(id="video-queue", cursor_type="row")
            with Vertical(id="verify-panel", classes="panel"):
                yield Static("OUTPUT INTEGRITY", classes="heading")
                yield Static(id="integrity", markup=False)
                yield Static(id="verification-job", markup=False, classes="muted")
                yield DataTable(id="verified-outputs", cursor_type="row")
                yield Button("New split", id="new-split", variant="primary")
            with Vertical(id="monitor", classes="panel"):
                yield Static(id="live-meta", markup=False)
                yield ProgressBar(show_eta=False, id="progress")
                yield Static(id="counts", markup=False)
            yield Static("Ready", id="state", markup=False)
            with Horizontal(id="actions", classes="buttons"):
                yield Button("Preview split", id="preview")
                yield Button("Start split", id="start", variant="primary", disabled=True)
                yield Button("Pause", id="pause", disabled=True)
                yield Button("Stop", id="stop", variant="error", disabled=True)
            with Horizontal(id="tools", classes="buttons"):
                yield Button("Jobs", id="history")
                yield Button("Resume", id="resume")
                yield Button("Retry", id="retry")
                yield Button("Deep Verify", id="verify")
                yield Button("Export report", id="report")
                yield Button("GIF / Stickers", id="exports")
            yield Static(id="action-job-id", markup=False, classes="muted")
            with Horizontal(id="details"):
                with Vertical(id="live-panel", classes="panel"):
                    yield Static("CLIP TIMELINE / LIVE STATUS", classes="heading")
                    yield DataTable(id="live-clips", cursor_type="row")
                with Vertical(id="batch-detail-panel", classes="panel"):
                    yield Static("CLIP TIMELINE", classes="heading")
                    yield Static(
                        "Select a video to see its clips.", id="batch-detail", markup=False
                    )
                    yield DataTable(id="batch-clips", cursor_type="row")
                with Vertical(id="activity", classes="panel"):
                    yield Static("LIVE ACTIVITY", classes="heading")
                    yield RichLog(id="log", min_width=1, max_lines=100, wrap=True, markup=False)
    yield Footer()


def preview_text(plan: dict[str, Any]) -> str:
    return (
        f"{plan['clip_count']} planned clips · {plan['total_duration_seconds']:.1f}s total\n"
        f"Estimated output {plan['estimated_total_bytes'] / (1024**2):.2f} MiB\n"
        f"Feasibility {plan['feasibility']['verdict']} · {plan['feasibility']['meaning']}"
    )


def timeline(plan: dict[str, Any], width: int) -> Text:
    """Map clip edges to columns across the source's planned range."""
    clips = plan["boundaries"]
    if not clips:
        return Text()
    start, end = clips[0]["start_us"], clips[-1]["end_us"]
    width = max(1, min(width, 80))
    bar = ["━"] * width
    first, last = timecode(start), timecode(end)
    labels = list(first.ljust(width))
    last_column = width - len(last)
    previous_end = len(first)
    for clip in clips[:-1]:
        edge = clip["end_us"]
        column = round((width - 1) * (edge - start) / max(1, end - start))
        bar[column] = "┿"
        label = timecode(edge)
        left = column - len(label) // 2
        if left > previous_end and left + len(label) < last_column:
            labels[left : left + len(label)] = label
            previous_end = left + len(label)
    if last_column > len(first):
        labels[last_column:] = last
    else:
        labels = list(f"{first} → {last}")
    return Text.assemble(("".join(bar), CYAN), "\n", ("".join(labels), MUTED))
