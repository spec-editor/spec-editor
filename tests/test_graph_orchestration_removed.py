"""Regression: graph orchestration is gone from code and build."""

import subprocess
from pathlib import Path

from src.tracing import implements_module

implements_module("COM-360")


ROOT = Path(__file__).resolve().parents[1]
FILES = ("src/agents/supervisor_graph.py", "src/agents/langgraph_agent.py")


def _grep(pattern: str, *paths: str) -> str:
    dirs = [p for p in paths if (ROOT / p).exists()]
    out = subprocess.run(
        ["grep", "-rnEi", pattern, *dirs, "--include=*.py"],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    return out.stdout


def test_graph_files_absent():
    for f in FILES:
        assert not (ROOT / f).exists(), f


def test_no_langgraph_or_agent_impl_in_code():
    assert _grep(r"\blanggraph\b|\bagent_impl\b", "src", "plugins") == ""


def test_no_langgraph_in_build():
    for name in ("pyproject.toml", "requirements.txt", "requirements-dev.txt"):
        p = ROOT / name
        if p.exists():
            assert "langgraph" not in p.read_text().lower(), name
