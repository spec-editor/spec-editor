"""Every journal record carries the project key."""

import yaml

from src.journal.reader import JournalReader
from src.journal.writer import JournalWriter
from src.tracing import implements_module

implements_module("FIE-028", "FIE-029")


def _project(path, key):
    path.mkdir(parents=True)
    (path / "project.yaml").write_text(yaml.safe_dump({"key": key}))
    return path


def test_journal_project_key_stamped_on_every_record(tmp_path):
    project = _project(tmp_path / "app", "demo")
    with JournalWriter(project) as writer:
        writer.append("llm/call-finished", {"model": "m"}, run_id="r1")
        writer.append("element/created", {"x": 1}, run_id="r1")
        assert writer.stamp_project() == "demo"
    events = list(JournalReader(project).iter_events())
    assert events
    assert {e.payload["project"] for e in events} == {"demo"}


def test_journal_project_key_overrides_caller_value(tmp_path):
    project = _project(tmp_path / "app", "demo")
    with JournalWriter(project) as writer:
        stored = writer.append("llm/call-finished", {"project": "other"}, run_id="r1")
    assert stored.payload["project"] == "demo"
