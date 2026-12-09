""""""

from src.agents.migrate_config import migrate_agents_config
from src.agents.registry import AgentRegistry
from src.tracing import implements_module

implements_module("COM-1737")


def test_migrate_agents_config_removes_dialogue_only(tmp_path, monkeypatch):
    monkeypatch.setattr("src.tracing._process_project", tmp_path.resolve())
    (tmp_path / "project.yaml").write_text("key: t\n", encoding="utf-8")
    f = tmp_path / "agents.yaml"
    f.write_text(
        "agents:\n  agent_1: {provider: openai, model: m}\nmax_rounds: 3\n",
        encoding="utf-8",
    )
    assert migrate_agents_config(tmp_path) == "removed"
    assert not f.exists() and (tmp_path / "agents.yaml.v1.bak").exists()
    assert AgentRegistry.load(tmp_path).config.source == "default"


def test_migrate_agents_config_converts(tmp_path, monkeypatch):
    monkeypatch.setattr("src.tracing._process_project", tmp_path.resolve())
    (tmp_path / "project.yaml").write_text("key: t\n", encoding="utf-8")
    f = tmp_path / "agents.yaml"
    f.write_text(
        "version: 1\nagents:\n  agent_1: {model: m}\n  coder: {role: coder, name: C}\nmax_rounds: 3\n",
        encoding="utf-8",
    )
    assert migrate_agents_config(tmp_path) == "converted"
    reg = AgentRegistry.load(tmp_path)
    assert reg.config.source == "v2" and "coder" in reg.config.agents
    assert migrate_agents_config(tmp_path) == "none"
