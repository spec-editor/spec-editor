"""Stdio MCP launcher for the Spec Editor Claude Code plugin."""

from __future__ import annotations

import os
import sys

from spec_editor.main import cli


def main() -> None:
    project_dir = os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()
    sys.argv = ["spec-editor", "mcp", "-p", project_dir]
    cli()


if __name__ == "__main__":
    main()
