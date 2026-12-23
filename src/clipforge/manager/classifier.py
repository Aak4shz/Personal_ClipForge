"""Error classification for fault tolerance (Phase 10, FR-FT-04).

Every FFmpeg failure is classified into exactly one of four classes before any
action is taken (RULE-11: classify first, act second, commit third). The
classification lives here in one table so every caller uses the same answer.
"""

from __future__ import annotations

from dataclasses import dataclass

# Stderr patterns, most specific first. A pattern matches when it appears
# anywhere in FFmpeg's stderr (case-insensitive).
_TRANSIENT_PATTERNS: tuple[str, ...] = (
    "interrupted by user",
    "connection reset",
    "connection timed out",
    "timed out",
    "no space left on device",
    "resource temporarily unavailable",
)

# Patterns that mean this clip itself is bad and will never succeed (RULE-14:
# permanent errors are never retried).
_PERMANENT_CLIP_PATTERNS: tuple[str, ...] = (
    "memory limit exceeded",
    "invalid data found when processing input",
    "could not find codec parameters",
    "invalid stream specifier",
    "header damaged",
    "moov atom not found",
    "file truncated",
    "corrupt",
    "invalid codec",
)

# Patterns that mean the job itself cannot continue on this machine.
_FATAL_JOB_PATTERNS: tuple[str, ...] = (
    "ffmpeg not found",
    "command not found",
    "permission denied",
    "no such file or directory",
)


class FaultClass:
    """One of the four fault classes from FR-FT-04."""

    TUNING = "tunable"  # optimizer can adjust bitrate/CRF and retry
    TRANSIENT = "transient"  # retry on the fixed 2/5/10 s schedule
    PERMANENT_CLIP = "permanent_clip"  # no retry; mark FAILED, continue job
    FATAL_JOB = "fatal_job"  # pause safely; protect completed clips


@dataclass(frozen=True)
class Fault:
    """The classified fault for one failed encode."""

    clip_class: str
    meaning: str
    fix: str
    retryable: bool


def classify(exit_code: int, stderr_tail: str) -> Fault:
    """Classify one encode failure into its fault class.

    Args:
        exit_code: FFmpeg's exit code.
        stderr_tail: Bounded tail of FFmpeg stderr output.

    Returns:
        A :class:`Fault` naming the class, a human meaning, a suggested fix,
        and whether the clip is retriable.
    """
    text = stderr_tail.lower()

    # 137 = SIGKILL, 143 = SIGTERM: the process was killed externally or by
    # our own watchdog/kill ladder — that is a transient fault we may retry.
    if exit_code in (137, 143):
        return Fault(
            clip_class=FaultClass.TRANSIENT,
            meaning="encode was killed or timed out; safe to retry once",
            fix="retry the clip on the fixed delay schedule",
            retryable=True,
        )

    if exit_code == 255:
        # FFmpeg exits 255 on many unrecoverable decode errors.
        for pat in _PERMANENT_CLIP_PATTERNS:
            if pat in text:
                return Fault(
                    clip_class=FaultClass.PERMANENT_CLIP,
                    meaning=f"clip is undecodable: {pat}",
                    fix="do not retry; the clip itself is corrupt or unsupported",
                    retryable=False,
                )
        # Otherwise 255 with no matched pattern is transient and retriable.
        return Fault(
            clip_class=FaultClass.TRANSIENT,
            meaning="FFmpeg exited 255 with no matched pattern",
            fix="retry once on the delay schedule",
            retryable=True,
        )

    if exit_code == 1:
        for pat in _FATAL_JOB_PATTERNS:
            if pat in text:
                return Fault(
                    clip_class=FaultClass.FATAL_JOB,
                    meaning=f"the job cannot continue: {pat}",
                    fix="check the installation and permissions, then re-run",
                    retryable=False,
                )
        for pat in _PERMANENT_CLIP_PATTERNS:
            if pat in text:
                return Fault(
                    clip_class=FaultClass.PERMANENT_CLIP,
                    meaning=f"clip is undecodable: {pat}",
                    fix="do not retry; mark FAILED and continue the job",
                    retryable=False,
                )
        # Generic exit 1 is treated as transient and retriable.
        return Fault(
            clip_class=FaultClass.TRANSIENT,
            meaning="generic encode failure",
            fix="retry once on the delay schedule",
            retryable=True,
        )

    for pat in _FATAL_JOB_PATTERNS:
        if pat in text:
            return Fault(
                clip_class=FaultClass.FATAL_JOB,
                meaning=f"the job cannot continue: {pat}",
                fix="check the installation and permissions, then re-run",
                retryable=False,
            )

    # Anything else we do not recognize is treated conservatively as a
    # permanent clip error so a bad clip never blocks the whole job.
    return Fault(
        clip_class=FaultClass.PERMANENT_CLIP,
        meaning=f"unrecognized encode failure (exit {exit_code})",
        fix="do not retry; mark FAILED and continue the job",
        retryable=False,
    )
