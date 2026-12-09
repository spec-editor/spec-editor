"""COM-360 AC-3: the graph orchestration is gone, nothing references it."""

from pathlib import Path

from src.tracing import implements_module

implements_module("COM-360")


ROOT = Path(__file__).resolve().parents[2]
FORBIDDEN = ("agent_impl", "langgraph")
BUILD_FILES = ("pyproject.toml", "Makefile", "requirements.txt")


def test_graph_files_absent():
    assert not (ROOT / "src/agents/supervisor_graph.py").exists()
    assert not (ROOT / "src/agents/langgraph_agent.py").exists()


def test_no_mentions_in_code_or_build():
    files = list((ROOT / "src").rglob("*.py"))
    files += [
        p for source in (ROOT / "plugins").glob("*/src") for p in source.rglob("*.py")
    ]
    files += [ROOT / n for n in BUILD_FILES if (ROOT / n).is_file()]
    hits = [
        str(p.relative_to(ROOT))
        for p in files
        if p.resolve() != Path(__file__).resolve()
        and any(w in p.read_text(errors="ignore") for w in FORBIDDEN)
    ]
    assert not hits, hits
