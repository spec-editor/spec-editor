"""Registry record for a test project, created in the test's own temp home."""

import json
from pathlib import Path

import pytest

from src import tracing
from src.config.project_registry import register_project, registry_home
from src.tracing import implements_module

implements_module("COM-1369")


def register_engine(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    key: str,
    project: Path,
    url: str = "http://127.0.0.1:48088/mcp",
) -> Path:
    """Register ``project`` under ``key`` with the engine port of ``url`` in ``tmp_path/home``."""
    home = tmp_path / "home"
    monkeypatch.setenv("SPEC_EDITOR_HOME", str(home))
    project.mkdir(parents=True, exist_ok=True)
    record = register_project(registry_home(), key, project)
    record["port"] = int(url.rsplit(":", 1)[1].split("/")[0])
    record["ports"] = {"mcp": record["port"], "ui": record["port"] + 1}
    registry = home / "projects.json"
    registry.write_text(json.dumps({**json.loads(registry.read_text()), key: record}))
    # The process serves this project: its journal events land in its own journal.
    monkeypatch.setattr(tracing, "_process_project", project.resolve())
    return project
