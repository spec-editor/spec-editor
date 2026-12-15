"""COM-1931: a failed duty pass raises one operator incident naming the exception."""

from __future__ import annotations

import pytest

from src.agents import operator_on_duty as od


@pytest.fixture
def events(monkeypatch):
    got: list[tuple[tuple, dict]] = []
    monkeypatch.setattr(
        "src.tracing.emit_op_event",
        lambda *a, **k: (
            got.append((a, k)) if a and a[0] == "delivery/incident" else None
        ),
    )
    return got


def _boom() -> None:
    raise ValueError("settings refused")


def _failure() -> ValueError:
    try:
        _boom()
    except ValueError as exc:
        return exc
    raise AssertionError


def test_incident_names_class_message_and_frame(events, tmp_path):
    od.report_duty_pass_failure(tmp_path, _failure())
    assert len(events) == 1
    args, kwargs = events[0]
    assert args[0] == "delivery/incident"
    summary = args[3]["summary"]
    assert "ValueError" in summary
    assert "settings refused" in summary
    assert "_boom" in summary


def test_one_incident_per_lock_episode(events, tmp_path):
    episode: set[str] = set()
    locked = RuntimeError("database is locked")
    od.report_duty_pass_failure(tmp_path, locked, episode)
    od.report_duty_pass_failure(tmp_path, locked, episode)
    assert len(events) == 1
    episode.clear()  # a pass completed
    od.report_duty_pass_failure(tmp_path, locked, episode)
    assert len(events) == 2
