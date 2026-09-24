"""Shared CLI configuration loading helpers (FR-CFG-01)."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from clipforge.core.config import ClipForgeConfig, default_config_path, load_config


def load_cli_config(
    config_file: Path | None = None,
    overrides: Mapping[str, Any] | None = None,
) -> ClipForgeConfig:
    """Load effective CLI configuration with precedence CLI > config.yaml > defaults.

    If ``config_file`` is omitted, loads ``default_config_path()`` automatically
    when that file exists.
    """
    resolved_file = config_file
    if resolved_file is None:
        default_path = default_config_path()
        if default_path.is_file():
            resolved_file = default_path
    return load_config(config_file=resolved_file, overrides=overrides)
