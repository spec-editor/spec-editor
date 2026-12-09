"""Queue entry priority passes through the role queue view unchanged."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from src.extensions import registry
from src.mcp.journal_tools import element_view
from src.tracing import implements_module

implements_module("FIE-032")


class _Delivery:
    """Stand-in for the delivery plugin: one comparison rule for every role,
    null priority last, equal values by enqueue time."""

    def role_queue_view(
        self, entries: list[dict[str, Any]], cards: list[tuple[str, str]]
    ) -> list[dict[str, Any]]:
        mine = [e for e in entries if e["role"] == cards[0][0]]
        mine.sort(
            key=lambda e: (
                e["priority"] is None,
                -(e["priority"] or 0),
                e["enqueued_at"],
            )
        )
        return [{**e, "queued": True} for e in mine]


class _Storage:
    def read_element(self, element_id: str) -> Any:
        return SimpleNamespace(
            id=element_id,
            element_type="role",
            title=element_id,
            content="",
            attributes={},
            parent=None,
            children=[],
            relationships={},
            status="draft",
        )


@pytest.fixture(autouse=True)
def _delivery(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(registry, "get_extension", lambda point: _Delivery())


def _queue(tmp_path: Path, role: str, entries: list[dict[str, Any]]) -> list[dict]:
    view = element_view(
        tmp_path,
        _Storage(),
        element_id=role,
        time="run-time",
        queue_entries=entries,
    )
    return view["queue"]


def _entry(role: str, task: str, priority: Any, at: float = 1.0) -> dict[str, Any]:
    return {
        "task_id": task,
        "role": role,
        "priority": priority,
        "enqueued_at": at,
    }


def test_stored_value_is_passed_through_unchanged(tmp_path: Path) -> None:
    queue = _queue(tmp_path, "coding", [_entry("coding", "P::1", 7)])
    assert queue[0]["priority"] == 7


def test_read_does_not_recompute_priority(tmp_path: Path) -> None:
    entries = [_entry("coding", "P::1", 3)]
    first = _queue(tmp_path, "coding", entries)
    second = _queue(tmp_path, "coding", entries)
    assert first[0]["priority"] == second[0]["priority"] == 3
    assert entries[0]["priority"] == 3


def test_override_updates_the_standing_entry(tmp_path: Path) -> None:
    entries = [_entry("coding", "P::1", 1), _entry("coding", "P::2", 2)]
    assert [e["task_id"] for e in _queue(tmp_path, "coding", entries)] == [
        "P::2",
        "P::1",
    ]
    entries[0]["priority"] = 9
    queue = _queue(tmp_path, "coding", entries)
    assert [e["task_id"] for e in queue] == ["P::1", "P::2"]
    assert queue[0]["priority"] == 9


def test_null_is_distinct_from_zero(tmp_path: Path) -> None:
    queue = _queue(
        tmp_path,
        "coding",
        [_entry("coding", "P::1", None), _entry("coding", "P::2", 0)],
    )
    by_id = {e["task_id"]: e["priority"] for e in queue}
    assert by_id["P::1"] is None
    assert by_id["P::2"] == 0
    assert queue[0]["task_id"] == "P::2"  # 0 is set, null goes last


def test_missing_priority_key_reads_as_null(tmp_path: Path) -> None:
    entry = {"task_id": "P::1", "role": "coding", "enqueued_at": 1.0}
    assert _queue(tmp_path, "coding", [entry])[0]["priority"] is None


@pytest.mark.parametrize("role", ["coding", "review", "testing"])
def test_same_ordering_for_every_role(tmp_path: Path, role: str) -> None:
    entries = [
        _entry(role, "P::a", None),
        _entry(role, "P::b", 5),
        _entry(role, "P::c", 0),
        _entry(role, "P::d", 9),
    ]
    queue = _queue(tmp_path, role, entries)
    assert [e["task_id"] for e in queue] == ["P::d", "P::b", "P::c", "P::a"]
