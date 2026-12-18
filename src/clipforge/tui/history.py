"""Select a recorded job without retyping paths."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from textual import on
from textual.app import ComposeResult
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, DataTable, Static


class JobHistory(ModalScreen[tuple[int, Path, Path] | None]):
    CSS = """
    JobHistory { align: center middle; background: $background 65%; }
    #history-panel { width: 94%; height: 80%; padding: 1; border: round $accent; }
    #job-table { height: 1fr; }
    """

    def __init__(self, jobs: list[dict[str, Any]]) -> None:
        super().__init__()
        self.jobs = jobs

    def compose(self) -> ComposeResult:
        with Vertical(id="history-panel"):
            yield Static("Recorded jobs · choose one to load its paths.", markup=False)
            yield DataTable(cursor_type="row", id="job-table")
            yield Button("Close", id="close-history")

    def on_mount(self) -> None:
        table = self.query_one(DataTable)
        table.add_columns("ID", "State", "Clips", "Input", "Output")
        for n, job in enumerate(self.jobs):
            table.add_row(
                str(job["id"]),
                str(job["state"]),
                f"{job['completed_clips']}/{job['total_clips']}",
                Path(job["input_path"]).name,
                str(job["output_dir"]),
                key=str(n),
            )
        table.focus()

    @on(DataTable.RowSelected)
    def choose(self, event: DataTable.RowSelected) -> None:
        if event.row_key.value is not None:
            job = self.jobs[int(event.row_key.value)]
            self.dismiss((int(job["id"]), Path(job["input_path"]), Path(job["output_dir"])))

    @on(Button.Pressed, "#close-history")
    def close_history(self) -> None:
        self.dismiss(None)

    def key_escape(self) -> None:
        self.dismiss(None)
