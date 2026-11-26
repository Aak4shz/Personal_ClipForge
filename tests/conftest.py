"""Global pytest fixtures: isolate XDG directories from the user's home folder."""

from __future__ import annotations

from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def _isolate_xdg_paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep tests from reading or mutating ~/.config, ~/.local/share, or ~/.local/state."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / ".xdg_config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / ".xdg_data"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / ".xdg_state"))
