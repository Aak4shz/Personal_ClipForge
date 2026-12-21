"""Check install metadata and the public terminal workspace launcher."""

from __future__ import annotations

import importlib
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from clipforge import __version__
from clipforge.tui.app import ClipForgeTUI

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_fr_cli_04_version_single_source_and_pyproject_dynamic() -> None:
    """Version lives once in clipforge.__version__ and pyproject keeps GPL-3.0-only."""
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    project = pyproject["project"]
    assert project["name"] == "personal-clipforge"
    assert project["scripts"] == {"psclip": "clipforge.tui.launcher:run"}
    assert "version" in project.get("dynamic", [])
    assert "version" not in project
    assert pyproject["tool"]["setuptools"]["dynamic"]["version"] == {
        "attr": "clipforge.__version__"
    }
    assert project["license"] == "GPL-3.0-only"

    runtime_deps = " ".join(project["dependencies"]).lower()
    assert "textual>=8,<9" in runtime_deps
    assert "tui" not in project["optional-dependencies"]
    for dev_pkg in ("pytest", "mypy", "ruff"):
        assert dev_pkg not in runtime_deps


def _entry_point() -> str:
    metadata = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    module, function = metadata["project"]["scripts"]["psclip"].split(":")
    return f"from {module} import {function}; {function}()"


def test_psclip_opens_tui_without_arguments(monkeypatch: pytest.MonkeyPatch) -> None:
    metadata = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    module, function = metadata["project"]["scripts"]["psclip"].split(":")
    opened: list[ClipForgeTUI] = []
    monkeypatch.setattr(sys, "argv", ["psclip"])
    monkeypatch.setattr(ClipForgeTUI, "run", lambda self: opened.append(self))

    getattr(importlib.import_module(module), function)()

    assert len(opened) == 1


def test_psclip_exposes_only_workspace_options() -> None:
    def invoke(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-c", _entry_point(), *args],
            capture_output=True,
            text=True,
            check=False,
        )

    help_result = invoke("--help")
    assert help_result.returncode == 0
    assert "Open the ClipForge terminal workspace." in help_result.stdout
    assert "--show-completion" not in help_result.stdout
    assert "--version" in help_result.stdout
    assert invoke("--version").stdout.strip() == f"psclip {__version__}"
    for command in ("split", "batch", "tui", "doctor", "resume"):
        rejected = invoke(command)
        assert rejected.returncode == 2
        assert "unrecognized arguments" in rejected.stderr


def test_psclip_manual_describes_launcher() -> None:
    man_path = REPO_ROOT / "docs" / "psclip.1"
    man_raw = man_path.read_text(encoding="utf-8")
    assert f'"psclip {__version__}"' in man_raw.splitlines()[0]
    man_plain = man_raw.replace(r"\-", "-")
    assert "--help" in man_plain
    assert "--version" in man_plain
    assert "--show-completion" not in man_plain

    if shutil.which("groff") is not None:
        proc = subprocess.run(
            ["groff", "-man", "-Tutf8", "-ww", str(man_path)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr
        assert proc.stderr.strip() == "", f"groff warnings: {proc.stderr}"


def test_m9_pkgbuild_metadata_and_artifacts() -> None:
    """The release recipe ships the launcher and its man page."""
    pkgbuild = (REPO_ROOT / "PKGBUILD").read_text(encoding="utf-8")
    assert "pkgname=personal-clipforge" in pkgbuild
    assert "conflicts=('clipforge')" in pkgbuild
    version = next(
        line.removeprefix("pkgver=") for line in pkgbuild.splitlines() if line.startswith("pkgver=")
    )
    assert "license=('GPL-3.0-only')" in pkgbuild
    assert "'ffmpeg'" in pkgbuild
    assert "docs/psclip.1" in pkgbuild
    assert "python-textual>=8" in pkgbuild
    assert "usr/share/bash-completion" not in pkgbuild
    assert "usr/share/zsh" not in pkgbuild

    if shutil.which("makepkg") is not None:
        proc = subprocess.run(
            ["makepkg", "--printsrcinfo"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr
        assert "pkgname = personal-clipforge" in proc.stdout
        assert "conflicts = clipforge" in proc.stdout
        assert f"pkgver = {version}" in proc.stdout
        assert "depends = ffmpeg" in proc.stdout
