"""Tests for ``chat``'s ``model``/``usage``/``cost_usd`` fields
(src/mcp/system_tools.py's ``spec_editor_system`` tool).

``list_tasks``'s flat/filterable ``items`` list and ``task_log`` (task
9.4) are covered by the plugin's own test suite (both commands are
plugin-owned).
"""

from __future__ import annotations

import shutil
from pathlib import Path

from src.mcp.system_tools import handle_system_command

_EXAMPLE_AGENTS_YAML = Path(__file__).resolve().parent.parent / "data" / "agents.example.yaml"
# The bundled default methodology (tracked); never the repository root's own
# project file, which is local state and absent from a fresh checkout.
_METHODOLOGY_YAML = Path(__file__).resolve().parent.parent / "data" / "methodology.yaml"


# ======================================================================
# Fixture project
# ======================================================================


def _make_project(tmp_path: Path, *, llm_provider: str | None = "fake") -> Path:
    """A project with agents.yaml (coder-1/coder-2/qa-1/devops/project-mgr)
    and, optionally, a `local.yaml: llm:` block selecting a provider (the
    ``fake`` provider by default — no real LLM credentials needed)."""
    shutil.copyfile(_METHODOLOGY_YAML, tmp_path / "methodology.yaml")
    shutil.copyfile(_EXAMPLE_AGENTS_YAML, tmp_path / "agents.yaml")
    (tmp_path / "source").mkdir(exist_ok=True)
    if llm_provider:
        (tmp_path / "local.yaml").write_text(
            f"llm:\n  provider: {llm_provider}\n  model: echo\n", encoding="utf-8"
        )
    return tmp_path


def _call(project: Path, command: str, **kwargs) -> dict:
    return handle_system_command({"command": command, "project_path": str(project), **kwargs})


# ======================================================================
# chat — model/usage/cost_usd
# ======================================================================


class TestChat:
    def test_fake_provider_reply_and_metadata(self, tmp_path: Path) -> None:
        project = _make_project(tmp_path, llm_provider="fake")
        result = _call(project, "chat", agent="coder-1", message="ping")
        assert result["status"] == "ok"
        assert result["reply"].startswith("echo: ping")
        assert result["model"] == "fake/echo"
        assert result["usage"]["prompt_tokens"] > 0
        assert result["cost_usd"] == 0.0

    def test_history_round_trips(self, tmp_path: Path) -> None:
        project = _make_project(tmp_path, llm_provider="fake")
        history = [
            {"role": "user", "content": "hello"},
            {"role": "assistant", "content": "hi"},
        ]
        result = _call(project, "chat", agent="coder-1", message="ping", history=history)
        assert result["status"] == "ok"
        assert "ping" in result["reply"]

    def test_unknown_agent_is_an_error(self, tmp_path: Path) -> None:
        project = _make_project(tmp_path, llm_provider="fake")
        result = _call(project, "chat", agent="no-such-agent", message="ping")
        assert result["status"] == "error"

    def test_missing_message_is_an_error(self, tmp_path: Path) -> None:
        project = _make_project(tmp_path, llm_provider="fake")
        result = handle_system_command(
            {"command": "chat", "project_path": str(project), "agent": "coder-1"}
        )
        assert result["status"] == "error"
