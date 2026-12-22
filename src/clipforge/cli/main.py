"""Private argument dispatcher for the workspace's media worker.

The CLI layer parses, validates, and renders results and errors; it holds no
processing logic. Uncaught ClipForgeError instances render here with the exit
code from the documented table (FR-CLI-02).
"""

from __future__ import annotations

import functools
from collections.abc import Callable
from typing import Any

import typer

from clipforge import __version__
from clipforge.cli.commands import (
    batch,
    benchmark,
    cancel,
    clean,
    config,
    doctor,
    info,
    probe,
    queue,
    report,
    reprocess,
    resume,
    retry,
    split,
    status,
    verify,
)
from clipforge.cli.exit_codes import ExitCode
from clipforge.core.errors import (
    ClipForgeError,
    DependencyError,
    FatalJobError,
    OversizeResult,
    PermanentClipError,
    QualityGateFail,
    TransientFault,
    UsageError,
)
from clipforge.monitoring.logs import escape_controls

app = typer.Typer(
    help="Split local videos into verified 10-second WebM clips, each under a hard size cap.",
    no_args_is_help=True,
    add_completion=False,
)


def _wrap_command(cmd_func: Callable[..., Any]) -> Callable[..., Any]:
    """Wrap a command function to catch ClipForgeError and map to exit codes.

    This works both for direct app() calls (tests via CliRunner) and
    for the run() wrapper (production).
    """

    @functools.wraps(cmd_func)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return cmd_func(*args, **kwargs)
        except ClipForgeError as error:
            _render_error(error)
            raise typer.Exit(code=_exit_code_for(error)) from None
        except KeyboardInterrupt:
            typer.echo("interrupted", err=True)
            raise typer.Exit(code=ExitCode.INTERRUPTED.value) from None

    return wrapper


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(f"psclip {__version__}")
        raise typer.Exit


@app.callback()
def main(
    version: bool = typer.Option(
        False,
        "--version",
        callback=_version_callback,
        is_eager=True,
        help="Show the ClipForge version and exit.",
    ),
) -> None:
    """ClipForge: offline splitting into size-capped, verified WebM clips."""


# Registration order follows FR-CLI-01; wrap each command for exception handling
app.command("info", help="Version and environment information.")(_wrap_command(info.run))
app.command("doctor", help="Check the installed media stack and report what it supports.")(
    _wrap_command(doctor.run)
)
app.command("probe", help="Show input metadata and compatibility.")(_wrap_command(probe.run))
app.command("split", help="Plan or run a split into capped clips.")(_wrap_command(split.run))
app.command("batch", help="Split many videos in one run.")(_wrap_command(batch.run))
app.command("queue", help="List, pause, resume, and prioritize jobs.")(_wrap_command(queue.run))
app.command("status", help="Show job and clip states.")(_wrap_command(status.run))
app.command("resume", help="Continue an interrupted job.")(_wrap_command(resume.run))
app.command("retry", help="Re-run failed or review clips.")(_wrap_command(retry.run))
app.command("reprocess", help="Re-encode selected clips.")(_wrap_command(reprocess.run))
app.command("verify", help="Check a finished job against disk.")(_wrap_command(verify.run))
app.command("cancel", help="Cancel a paused or interrupted job.")(_wrap_command(cancel.run))
app.command("report", help="Print or export a job report.")(_wrap_command(report.run))
app.command("config", help="Show and validate configuration.")(_wrap_command(config.run))
app.command(
    "benchmark",
    help="Measure profiles and thread counts on this machine.",
)(_wrap_command(benchmark.run))
app.command("clean", help="Preview or remove orphan encoding files.")(_wrap_command(clean.run))

# Uncaught per-clip outcomes mean the run ended with issues, not that it crashed
_EXIT_CODES: tuple[tuple[type[ClipForgeError], int], ...] = (
    (UsageError, ExitCode.USAGE.value),
    (DependencyError, ExitCode.DEPENDENCY_MISSING.value),
    (PermanentClipError, ExitCode.COMPLETED_WITH_ISSUES.value),
    (OversizeResult, ExitCode.COMPLETED_WITH_ISSUES.value),
    (QualityGateFail, ExitCode.COMPLETED_WITH_ISSUES.value),
    (TransientFault, ExitCode.FATAL.value),
    (FatalJobError, ExitCode.FATAL.value),
)


def _exit_code_for(error: ClipForgeError) -> int:
    for cls, code in _EXIT_CODES:
        if isinstance(error, cls):
            return code
    return ExitCode.FATAL.value


def _render_error(error: ClipForgeError) -> None:
    typer.echo(f"error: {escape_controls(error.what)}", err=True)
    if error.meaning:
        typer.echo(escape_controls(error.meaning), err=True)
    if error.fix:
        typer.echo(f"fix: {escape_controls(error.fix)}", err=True)


def run() -> None:
    """Run an internal operation and map errors to worker exit codes."""
    try:
        app()
    except ClipForgeError as error:
        _render_error(error)
        raise SystemExit(_exit_code_for(error)) from None
    except KeyboardInterrupt:
        typer.echo("interrupted", err=True)
        raise SystemExit(ExitCode.INTERRUPTED.value) from None
