"""Delivery board lane cards follow the role queue ordering function."""

from __future__ import annotations

from typing import Any

import pytest

from src.extensions import registry
from src.mcp.journal_tools import _queue_ordered
from src.tracing import implements_module

implements_module("CON-089")


class _Delivery:
    def role_queue_view(
        self, entries: list[dict[str, Any]], cards: list[tuple[str, str]]
    ) -> list[dict[str, Any]]:
        return sorted(
            entries,
            key=lambda e: (
                not e["claimed"],
                e["priority"] is None,
                -(e["priority"] or 0),
                e["enqueued_at"],
            ),
        )


def test_card_order_follows_queue_ordering(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(registry, "get_extension", lambda point: _Delivery())
    entries = {
        "A": {"task_id": "p::1", "role": "coder", "priority": 1, "enqueued_at": 1},
        "B": {"task_id": "p::2", "role": "coder", "priority": 9, "enqueued_at": 2},
        "C": {"task_id": "p::3", "role": "coder", "priority": 5, "status": "claimed"},
    }
    rows = [{"element": k} for k in ("A", "B", "C", "D")]
    first = [r["element"] for r in _queue_ordered(rows, entries)]
    assert first == ["C", "B", "A", "D"]
    assert [r["element"] for r in _queue_ordered(rows, entries)] == first
