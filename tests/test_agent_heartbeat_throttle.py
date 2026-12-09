""""""

from __future__ import annotations

from pathlib import Path

import pytest

from src.journal import reset_journal_cache
from src.journal.context import run_context
from src.journal.reader import JournalReader
from src.journal.service_share import (
    HEARTBEAT,
    emit_agent_heartbeat,
    last_heartbeat_signal,
)
from src.tracing import implements_module

implements_module(
    "COM-715", note="``agent/heartbeat`` at most once a minute per process."
)


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    import src.journal.service_share as share

    monkeypatch.setattr(share, "_HEARTBEAT_WRITTEN", {})
    monkeypatch.setattr(share, "_LAST_SIGNAL", {})
    reset_journal_cache()
    yield
    reset_journal_cache()


def _heartbeats(project: Path) -> list:
    return list(JournalReader(project).iter_events(kinds=[HEARTBEAT]))


def test_agent_heartbeat_once_per_minute(tmp_path: Path):
    with run_context(project_path=tmp_path, agent="coding"):
        for i in range(10):
            emit_agent_heartbeat("coding", monotonic=1000.0 + i * 59 / 9)
        events = _heartbeats(tmp_path)
        assert len(events) == 1
        assert events[0].payload["role"] == "coding"
        assert events[0].payload["last_signal_ts"]
        # The suppressed signals still refreshed the in-memory state.
        assert last_heartbeat_signal("coding") >= events[0].payload["last_signal_ts"]

        emit_agent_heartbeat("coding", monotonic=1060.0)
        assert len(_heartbeats(tmp_path)) == 2


def test_agent_heartbeat_once_per_minute_first_signal_writes(tmp_path: Path):
    with run_context(project_path=tmp_path, agent="tester"):
        assert emit_agent_heartbeat("tester", monotonic=5.0) is not None
        assert emit_agent_heartbeat("tester", monotonic=6.0) is None
    assert len(_heartbeats(tmp_path)) == 1
