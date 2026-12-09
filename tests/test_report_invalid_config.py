""""""

import pytest

from src.agents.questions import QuestionList
from src.agents.registry import AgentRegistry
from src.journal.store import load_events
from src.tracing import implements_module

implements_module("COM-1738")


def test_report_invalid_config_once(tmp_path, monkeypatch):
    monkeypatch.setattr("src.tracing._process_project", tmp_path.resolve())
    (tmp_path / "project.yaml").write_text("key: t\n", encoding="utf-8")
    (tmp_path / "agents.yaml").write_text("agents:\n  a: {name: x}\n", encoding="utf-8")
    for _ in range(2):
        with pytest.raises(Exception):  # noqa: B017
            AgentRegistry.load(tmp_path)
    events = load_events(tmp_path, kinds=["config/invalid"], as_dicts=True)
    assert len(events) == 1
    qs = QuestionList(tmp_path).list_open()
    assert len(qs) == 1
    assert f"spec-editor migrate -p {tmp_path}" in qs[0].question
    assert str(tmp_path / "agents.yaml") in qs[0].question
