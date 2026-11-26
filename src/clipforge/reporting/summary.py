"""Terminal summary renderer for completed and incomplete jobs (FR-LOG-05)."""

from __future__ import annotations

from pathlib import Path

from rich.console import Console

from clipforge.core.constants import JobState
from clipforge.reporting.report import _recovery_command


def render_terminal_summary(
    console: Console,
    *,
    input_path: Path,
    output_dir: Path,
    state: JobState,
    total_clips: int,
    completed_clips: int,
    failed_clips: int,
    review_clips: int,
) -> None:
    """Print the end-of-run summary including exact recovery command if needed."""
    if state == JobState.COMPLETED:
        console.print(
            f"\n[bold green]Complete:[/bold green] All {completed_clips}/{total_clips} clips "
            f"published to [green]{output_dir}[/green]"
        )
        return

    if state == JobState.COMPLETED_WITH_ISSUES:
        console.print(
            f"\n[bold yellow]Completed with issues:[/bold yellow] "
            f"{completed_clips} completed, {review_clips} review, {failed_clips} failed"
        )
    elif state == JobState.INTERRUPTED:
        console.print(
            f"\n[bold yellow]Interrupted:[/bold yellow] {completed_clips}/{total_clips} completed"
        )
    elif state == JobState.PAUSED:
        console.print(
            f"\n[bold yellow]Paused:[/bold yellow] {completed_clips}/{total_clips} completed"
        )
    else:
        console.print(f"\n[bold red]Job failed:[/bold red] 0/{total_clips} clips completed")

    cmd = _recovery_command(input_path, output_dir, state, failed_clips, review_clips)
    if cmd:
        console.print(f"next: [cyan]{cmd}[/cyan]")
