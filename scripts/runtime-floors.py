"""Print the exact minimum runtime dependencies declared by the project."""

import tomllib
from pathlib import Path

project = Path(__file__).resolve().parents[1] / "pyproject.toml"
for dependency in tomllib.loads(project.read_text(encoding="utf-8"))["project"]["dependencies"]:
    name, _, version = dependency.partition(">=")
    if not name or not version or any(character in version for character in ",;<>="):
        raise ValueError(f"expected one minimum version for {dependency}")
    print(f"{name}=={version}")
