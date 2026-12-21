"""Public launcher for the ClipForge terminal workspace."""

from __future__ import annotations

import argparse

from clipforge import __version__


def run() -> None:
    parser = argparse.ArgumentParser(
        prog="psclip", description="Open the ClipForge terminal workspace.", allow_abbrev=False
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.parse_args()

    from clipforge.tui.app import ClipForgeTUI

    ClipForgeTUI().run()
