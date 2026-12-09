"""COM-935: /capabilities reports the revision the running server loaded."""

from __future__ import annotations

import json
from pathlib import Path

from src.mcp import server
from src.tracing import implements_module

implements_module("COM-935")


def test_capabilities_running_revision_from_build_marker(tmp_path: Path) -> None:
    """A promoted build carries no git: its own revision marker is read."""
    (tmp_path / ".blue-revision.json").write_text(json.dumps({"revision": "rev-abc"}))
    assert server._read_code_revision(tmp_path) == "rev-abc"


def test_capabilities_running_revision_is_the_loaded_one(monkeypatch) -> None:
    """The answer is what this process loaded, not re-read per request."""
    monkeypatch.setattr(server, "_LOADED_REVISION", "rev-loaded")
    payload = server._build_capabilities_payload(None)
    assert payload["core"]["revision"] == "rev-loaded"
