"""File selection for terminals that forward dropped paths as pasted text."""

from __future__ import annotations

import shlex
from pathlib import Path
from typing import ClassVar
from urllib.parse import unquote, urlsplit

from rich.text import Text
from textual import events, on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.message import Message
from textual.screen import ModalScreen
from textual.widgets import Button, Input, OptionList, Static


def source_path(text: str) -> Path:
    """Resolve one local file, decoding terminal escaping or a local file URI."""
    # A literal path wins over URL/quoting interpretation if one already exists.
    if not text.strip():
        raise ValueError("Choose a video file first.")
    if "\x00" in text:
        raise ValueError("The video path contains an invalid character.")
    literal = Path(text).expanduser()
    if literal.is_file():
        return literal.resolve()
    value = text.strip()
    if "\n" in value or "\r" in value:
        raise ValueError("Drop one video at a time.")
    literal = Path(value).expanduser()
    if literal.is_file():
        return literal.resolve()

    # Quoted or escaped paths from terminal emulators are parsed, not executed.
    try:
        tokens = shlex.split(value)
    except ValueError:
        tokens = []
    for candidate in dict.fromkeys([value, *(tokens if len(tokens) == 1 else [])]):
        if candidate.lower().startswith("file:"):
            parts = urlsplit(candidate)
            if parts.query or parts.fragment or any(char.isspace() for char in candidate):
                continue
            if parts.netloc.lower() not in ("", "localhost"):
                raise ValueError("Choose a local file, not a remote file URL.")
            candidate = unquote(parts.path, errors="strict")
            if not candidate.startswith("/") or "\x00" in candidate:
                raise ValueError("The file URL is not a valid absolute local path.")
        path = Path(candidate).expanduser()
        if path.is_file():
            return path.resolve()

    if len(tokens) > 1 and all(
        token.lower().startswith("file:") or Path(token).expanduser().is_file() for token in tokens
    ):
        raise ValueError("Drop one video at a time.")
    raise ValueError("Video file not found. Try Browse, or drop one local video.")


def dropped_paths(text: str) -> tuple[Path, ...]:
    """Read one terminal drop, or a list of real local files, atomically."""
    try:
        return (source_path(text),)
    except ValueError as original:
        lines = text.strip().splitlines()
        parts = lines if len(lines) > 1 else shlex.split(text)
        if not 2 <= len(parts) <= 100:
            raise original from None
        try:
            return tuple(dict.fromkeys(source_path(part) for part in parts))
        except (ValueError, OSError, RuntimeError):
            raise original from None


class VideoInput(Input):
    """A valid dropped path replaces the prior source instead of appending."""

    class BatchDropped(Message):
        def __init__(self, paths: tuple[Path, ...]) -> None:
            super().__init__()
            self.paths = paths

    def _on_paste(self, event: events.Paste) -> None:
        event.prevent_default()
        event.stop()
        if self.disabled or not event.text:
            return
        try:
            paths = dropped_paths(event.text)
        except (ValueError, OSError, RuntimeError) as error:
            self.notify(str(error), severity="warning")
            return
        if len(paths) > 1:
            self.post_message(self.BatchDropped(paths))
            return
        selected = paths[0]
        self.value = str(selected)
        self.cursor_position = len(self.value)
        self.notify(f"Selected: {selected.name}")


class FilePicker(ModalScreen[Path | None]):
    """Browse local folders without entering a path by hand."""

    BINDINGS: ClassVar[list[Binding | tuple[str, str] | tuple[str, str, str]]] = [
        Binding("escape", "dismiss_picker", "Close", priority=True)
    ]

    CSS = """
    FilePicker { align: center middle; background: $background 65%; }
    #chooser { width: 85%; height: 85%; padding: 1 2; border: round $accent; }
    #folder { height: auto; margin-bottom: 1; }
    #local-files { height: 1fr; }
    #file-picker-buttons { height: auto; margin-top: 1; }
    #file-picker-buttons Button { margin-right: 1; }
    """

    def __init__(self, folder: Path) -> None:
        super().__init__()
        self.folder = folder
        self.entries: list[tuple[Path, bool]] = []

    def compose(self) -> ComposeResult:
        with Vertical(id="chooser"):
            yield Static("Choose a local video file", markup=False)
            yield Static(str(self.folder), id="folder", markup=False)
            yield OptionList(id="local-files")
            with Horizontal(id="file-picker-buttons"):
                yield Button("Up", id="folder-up")
                yield Button("Cancel", id="file-picker-close")

    def on_mount(self) -> None:
        self._show_folder(self.folder)
        self.query_one(OptionList).focus()

    def _show_folder(self, folder: Path) -> None:
        label = self.query_one("#folder", Static)
        try:
            entries = [(path, path.is_dir()) for path in folder.iterdir()]
        except OSError as error:
            label.update(f"Could not open {folder}: {error.strerror}")
            return
        self.folder = folder
        self.entries = sorted(entries, key=lambda entry: (not entry[1], entry[0].name.casefold()))
        label.update(str(folder))
        options = self.query_one(OptionList)
        options.clear_options()
        options.add_options(
            Text(path.name + ("/" if is_dir else "")) for path, is_dir in self.entries
        )
        options.highlighted = 0 if self.entries else None

    @on(OptionList.OptionSelected)
    def _select_entry(self, event: OptionList.OptionSelected) -> None:
        path, is_dir = self.entries[event.option_index]
        if is_dir:
            self._show_folder(path)
        elif path.is_file():
            self.dismiss(path)
        else:
            self.query_one("#folder", Static).update(f"File unavailable: {path.name}")

    @on(Button.Pressed, "#folder-up")
    def _up(self) -> None:
        self._show_folder(self.folder.parent)
        self.query_one(OptionList).focus()

    @on(Button.Pressed, "#file-picker-close")
    def action_dismiss_picker(self) -> None:
        self.dismiss(None)
