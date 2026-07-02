"""Unit tests for fault classification (Phase 10, FR-FT-04).

Every stderr sample maps to exactly one of the four classes without
misclassification.
"""

from __future__ import annotations

import pytest

from clipforge.manager.classifier import Fault, FaultClass, classify


def _samples() -> list[tuple[str, str, bool]]:
    """(stderr sample, expected class, expected retryable)."""
    return [
        # Transient: killed by signal / timeout / disk full
        ("ffmpeg exited with code 137", FaultClass.TRANSIENT, True),
        ("terminated by signal 143", FaultClass.TRANSIENT, True),
        ("no space left on device", FaultClass.TRANSIENT, True),
        ("connection timed out", FaultClass.TRANSIENT, True),
        # Permanent clip: corrupt / undecodable / truncated
        ("invalid data found when processing input", FaultClass.PERMANENT_CLIP, False),
        ("could not find codec parameters", FaultClass.PERMANENT_CLIP, False),
        ("header damaged", FaultClass.PERMANENT_CLIP, False),
        ("file truncated", FaultClass.PERMANENT_CLIP, False),
        ("invalid codec", FaultClass.PERMANENT_CLIP, False),
        ("moov atom not found", FaultClass.PERMANENT_CLIP, False),
        # Fatal job: ffmpeg missing / permission denied
        ("ffmpeg not found", FaultClass.FATAL_JOB, False),
        ("permission denied", FaultClass.FATAL_JOB, False),
        # Exit 255 with a permanent pattern
        ("exit 255: invalid data found when processing input", FaultClass.PERMANENT_CLIP, False),
        # Exit 255 with no matched pattern is transient
        ("exit 255: unknown error in filter graph", FaultClass.TRANSIENT, True),
        # Generic exit 1 is transient
        ("exit 1: some failure", FaultClass.TRANSIENT, True),
    ]


@pytest.mark.parametrize("stderr,expected_class,expected_retryable", _samples())
def test_classify_maps_every_sample_to_one_class(
    stderr: str, expected_class: str, expected_retryable: bool
) -> None:
    fault = classify(1, stderr)
    assert fault.clip_class == expected_class, f"for {stderr!r}"
    assert fault.retryable == expected_retryable, f"for {stderr!r}"
    assert isinstance(fault, Fault)
    assert fault.meaning
    assert fault.fix


def test_exit_137_is_transient_even_with_unknown_stderr() -> None:
    """A SIGKILL (137) is transient regardless of stderr text."""
    fault = classify(137, "random noise")
    assert fault.clip_class == FaultClass.TRANSIENT
    assert fault.retryable is True


def test_exit_255_without_pattern_is_transient() -> None:
    fault = classify(255, "just some ffmpeg output")
    assert fault.clip_class == FaultClass.TRANSIENT
    assert fault.retryable is True
