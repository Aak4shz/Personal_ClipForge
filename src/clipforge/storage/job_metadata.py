"""Bounded, versioned schemas for portable job metadata."""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
from typing import Annotated, Any, Literal, cast

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from clipforge.core.config import (
    FaultToleranceConfig,
    OptimizerConfig,
    OutputConfig,
    PerformanceConfig,
    ProcessingConfig,
    QualityConfig,
)
from clipforge.core.constants import MAX_JOB_CLIPS, ClipState, JobState
from clipforge.core.errors import UsageError
from clipforge.utils.paths import open_regular_file

METADATA_VERSION = 1
MAX_METADATA_BYTES = 64 * 1024 * 1024
_Int = Annotated[int, Field(ge=0, lt=2**63)]
_PositiveInt = Annotated[int, Field(gt=0, lt=2**63)]
_ClipCount = Annotated[int, Field(ge=0, le=MAX_JOB_CLIPS)]
_ClipIndex = Annotated[int, Field(gt=0, le=MAX_JOB_CLIPS)]
_Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
_PathText = Annotated[str, Field(min_length=1, max_length=4096, pattern=r"^[^\x00]+$")]
_JobState = Annotated[JobState, Field(strict=False)]
_ClipState = Annotated[ClipState, Field(strict=False)]


class MetadataError(UsageError):
    """A portable metadata file exists but cannot be used."""


class _Schema(BaseModel):
    model_config = ConfigDict(strict=True, allow_inf_nan=False)


class _ClipStatus(_Schema):
    index: _ClipIndex
    state: _ClipState
    error: str | None = None
    quality_metric: str | None = None
    quality_score: float | Literal["inf"] | None = None


class _Clip(_ClipStatus):
    start_us: _Int = 0
    duration_us: _PositiveInt = 1
    size_bytes: _Int = 0
    path: _PathText | None = None
    output_path: _PathText | None = None
    sha256: _Digest | None = None
    crf: Annotated[int, Field(ge=0, le=63)] = 32
    two_pass: bool = False
    size_attempts: _Int = 0
    fault_retries: _Int = 0
    total_encodes: _Int = 0
    error_message: str | None = None
    degradation: list[str] = Field(default_factory=list, max_length=32)
    quality_threshold: float | None = None


class _SnapshotRange(_Schema):
    start_us: _Int = 0
    end_us: _PositiveInt


class _Fingerprint(_Schema):
    size_bytes: _Int
    sha256: _Digest
    algorithm: Literal["sha256"] | None = None


class _Snapshot(_Schema):
    processing: ProcessingConfig | None = None
    output: OutputConfig | None = None
    optimizer: OptimizerConfig | None = None
    quality: QualityConfig | None = None
    fault_tolerance: FaultToleranceConfig | None = None
    performance: PerformanceConfig | None = None
    range: _SnapshotRange | None = None
    input_fingerprint: _Fingerprint | _Digest | None = None


class _JobMetadata(_Schema):
    schema_version: int = Field(default=METADATA_VERSION, ge=METADATA_VERSION, le=METADATA_VERSION)
    job_id: _PositiveInt
    clips: list[_Clip] = Field(max_length=MAX_JOB_CLIPS)
    completed_clips: _ClipCount = 0
    failed_clips: _ClipCount = 0
    review_clips: _ClipCount = 0

    def _check_counts(self, total: int) -> None:
        indices = {clip.index for clip in self.clips}
        if len(indices) != len(self.clips) or max(indices, default=0) > total:
            raise ValueError("clip indices are duplicated or outside the job plan")
        if self.completed_clips + self.failed_clips + self.review_clips > total:
            raise ValueError("clip counts exceed the job plan")


class ManifestDocument(_JobMetadata):
    clip_count: _ClipCount
    input_path: _PathText | None = None
    config_snapshot: _Snapshot | None = None
    state: _JobState | None = None
    total_clips: _ClipCount | None = None

    @model_validator(mode="after")
    def validate_counts(self) -> ManifestDocument:
        if self.clip_count != len(self.clips):
            raise ValueError("manifest clip_count does not match its records")
        total = self.total_clips
        self._check_counts(total if total is not None else MAX_JOB_CLIPS)
        return self


class _LargestClip(_Schema):
    index: _ClipIndex
    size_bytes: _Int
    path: _PathText | None = None


class ReportDocument(_JobMetadata):
    input_path: _PathText
    output_dir: _PathText
    state: _JobState
    expected_clips: _ClipCount
    total_encodes: _Int
    degraded_clips: _ClipCount
    largest_clip: _LargestClip | None = None
    total_time_seconds: Annotated[float, Field(ge=0)]
    failures: list[_ClipStatus] = Field(max_length=MAX_JOB_CLIPS)
    recovery_command: str | None = None
    recovery_action: str | None = None

    @model_validator(mode="after")
    def validate_counts(self) -> ReportDocument:
        self._check_counts(self.expected_clips)
        if (
            self.degraded_clips > self.expected_clips
            or any(item.index > self.expected_clips for item in self.failures)
            or (self.largest_clip and self.largest_clip.index > self.expected_clips)
        ):
            raise ValueError("report records exceed the job plan")
        return self


def _parse_float(value: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("metadata numbers must be finite")
    return number


def _unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key {key!a}")
        result[key] = value
    return result


def read_bounded_json(path: Path, limit: int) -> object:
    """Read portable JSON through one validated file descriptor."""
    with open_regular_file(path) as stream:
        if os.fstat(stream.fileno()).st_size > limit:
            raise ValueError(f"expected a JSON file of at most {limit:,} bytes")
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError(f"expected a JSON file of at most {limit:,} bytes")
    return json.loads(
        raw, parse_float=_parse_float, parse_constant=_parse_float, object_pairs_hook=_unique_keys
    )


def read_job_metadata(path: Path, schema: type[BaseModel]) -> dict[str, Any] | None:
    """Return a validated JSON object, or None when the file does not exist."""
    try:
        payload = read_bounded_json(path, MAX_METADATA_BYTES)
        schema.model_validate(payload)
    except FileNotFoundError:
        return None
    except ValidationError as exc:
        first = exc.errors(include_input=False, include_context=False, include_url=False)[0]
        raise MetadataError(
            what=f"invalid job metadata {path}",
            meaning=f"{first['loc']!a} {first['msg']!a}",
        ) from exc
    except (OSError, ValueError, RecursionError) as exc:
        raise MetadataError(what=f"invalid job metadata {path}", meaning=str(exc)) from exc
    return cast(dict[str, Any], payload)
