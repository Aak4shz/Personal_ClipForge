"""Unit tests for Phase 15 packaging, man page sync, and FR-CLI-04 completion."""

from __future__ import annotations

import shutil
import subprocess
import tomllib
from pathlib import Path

import typer.main
from rich.text import Text
from typer.testing import CliRunner

from clipforge import __version__
from clipforge.cli.main import app

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_fr_cli_04_version_single_source_and_pyproject_dynamic() -> None:
    """Version lives once in clipforge.__version__ and pyproject keeps GPL-3.0-only."""
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    project = pyproject["project"]
    assert project["name"] == "personal-clipforge"
    assert project["scripts"] == {"psclip": "clipforge.cli.main:run"}
    assert "version" in project.get("dynamic", [])
    assert "version" not in project
    assert pyproject["tool"]["setuptools"]["dynamic"]["version"] == {
        "attr": "clipforge.__version__"
    }
    assert project["license"] == "GPL-3.0-only"

    runtime_deps = " ".join(project["dependencies"]).lower()
    for dev_pkg in ("pytest", "mypy", "ruff"):
        assert dev_pkg not in runtime_deps


def test_fr_cli_04_shell_completion_flags_and_callbacks() -> None:
    """Typer registers completion flags and emits bash/zsh completions (FR-CLI-04)."""
    runner = CliRunner()
    help_res = runner.invoke(app, ["--help"])
    assert help_res.exit_code == 0
    help_text = Text.from_ansi(help_res.output).plain
    assert "--install-completion" in help_text
    assert "--show-completion" in help_text

    bash_res = runner.invoke(
        app,
        [],
        prog_name="psclip",
        env={"COMP_WORDS": "psclip ", "COMP_CWORD": "1", "_PSCLIP_COMPLETE": "complete_bash"},
    )
    assert bash_res.exit_code == 0
    assert "doctor" in bash_res.output
    assert "split" in bash_res.output

    zsh_res = runner.invoke(
        app,
        [],
        prog_name="psclip",
        env={"_TYPER_COMPLETE_ARGS": "psclip ", "_PSCLIP_COMPLETE": "complete_zsh"},
    )
    assert zsh_res.exit_code == 0
    assert "doctor" in zsh_res.output
    assert "split" in zsh_res.output

    version_res = runner.invoke(app, ["--version"])
    assert version_res.exit_code == 0
    assert version_res.output.strip() == f"psclip {__version__}"


def test_m9_man_page_covers_all_commands_and_options() -> None:
    """Every command and option exposed by the CLI is documented in docs/psclip.1."""
    man_path = REPO_ROOT / "docs" / "psclip.1"
    man_raw = man_path.read_text(encoding="utf-8")
    assert f'"psclip {__version__}"' in man_raw.splitlines()[0]
    # Unescape groff \- hyphens to inspect plain flag names.
    man_plain = man_raw.replace(r"\-", "-")

    root_cmd = typer.main.get_command(app)
    commands = getattr(root_cmd, "commands", {})
    assert len(commands) == 17

    for opt in root_cmd.params:
        if getattr(opt, "param_type_name", None) == "option":
            for flag in opt.opts:
                assert flag in man_plain, f"Missing global flag {flag} in {man_path.name}"

    for name, subcmd in commands.items():
        assert name in man_plain, f"Missing command {name} in {man_path.name}"
        for opt in subcmd.params:
            if getattr(opt, "param_type_name", None) == "option":
                for flag in opt.opts:
                    assert flag in man_plain, (
                        f"Missing option {flag} for command {name} in {man_path.name}"
                    )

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
    """The Arch recipe pins its stable source and ships CLI integration files."""
    pkgbuild = (REPO_ROOT / "PKGBUILD").read_text(encoding="utf-8")
    assert "pkgname=personal-clipforge" in pkgbuild
    assert "conflicts=('clipforge')" in pkgbuild
    version = next(
        line.removeprefix("pkgver=") for line in pkgbuild.splitlines() if line.startswith("pkgver=")
    )
    assert "/refs/tags/v$pkgver" in pkgbuild
    assert "license=('GPL-3.0-only')" in pkgbuild
    assert "'ffmpeg'" in pkgbuild
    assert "local _command=psclip" in pkgbuild
    assert "docs/$_command.1" in pkgbuild
    assert "usr/share/bash-completion/completions/$_command" in pkgbuild
    assert "usr/share/zsh/site-functions/_$_command" in pkgbuild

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
