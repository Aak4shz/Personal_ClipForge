"""Print the exact minimum runtime dependencies declared by the project."""

import re
import tomllib
from pathlib import Path

project = Path(__file__).resolve().parents[1] / "pyproject.toml"
for dependency in tomllib.loads(project.read_text(encoding="utf-8"))["project"]["dependencies"]:
    match = re.fullmatch(r"([a-zA-Z0-9_-]+)>=(\d+(?:\.\d+)*)(?:,<\d+(?:\.\d+)*)?", dependency)
    if match is None:
        raise ValueError(f"expected a minimum version for {dependency}")
    name, version = match.groups()
    print(f"{name}=={version}")
