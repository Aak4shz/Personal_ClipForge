"""The ``config`` command: show and validate effective configuration (FR-CFG-01..03)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated

import typer
import yaml
from rich.console import Console

from clipforge.cli.options import load_cli_config
from clipforge.core.config import default_config_path
from clipforge.core.constants import ExitCode


def run(
    file: Annotated[
        Path | None,
        typer.Option(
            "--file",
            "-f",
            help="Validate and show a specific YAML config file instead of the default path.",
        ),
    ] = None,
    show_path: Annotated[
        bool,
        typer.Option(
            "--path",
            help="Print the default config file path and exit.",
        ),
    ] = False,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Print the effective configuration as JSON."),
    ] = False,
) -> None:
    """Show and validate effective ClipForge configuration."""
    default_path = default_config_path()
    if show_path:
        typer.echo(str(default_path))
        raise typer.Exit(code=ExitCode.SUCCESS.value)

    cfg = load_cli_config(config_file=file)
    payload = cfg.model_dump(mode="json")

    if json_output:
        typer.echo(json.dumps(payload, indent=2))
        raise typer.Exit(code=ExitCode.SUCCESS.value)

    console = Console()
    source = (
        str(file)
        if file is not None
        else (str(default_path) if default_path.is_file() else "built-in defaults")
    )
    console.print(f"[bold cyan]ClipForge Config[/bold cyan] (source: {source})\n")
    typer.echo(yaml.safe_dump(payload, sort_keys=False).rstrip())
    raise typer.Exit(code=ExitCode.SUCCESS.value)
