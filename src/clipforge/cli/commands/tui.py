"""Optional Textual entry point. Normal CLI use does not import Textual."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from clipforge.cli.exit_codes import ExitCode


def run(
    video: Annotated[Path | None, typer.Argument(help="Optionally prefill the video file.")] = None,
) -> None:
    """Open the interactive video workspace."""
    try:
        from clipforge.tui.app import ClipForgeTUI
    except ModuleNotFoundError as error:
        if error.name != "textual":
            raise
        typer.echo(
            "Textual is not installed. From this checkout: pip install -e '.[tui]'", err=True
        )
        raise typer.Exit(code=ExitCode.DEPENDENCY_MISSING.value) from None
    ClipForgeTUI(video).run()
