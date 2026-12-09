"""Selection and storage budgets for episodic recall."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from src.journal.models import JournalEvent
from src.tracing import implements, implements_module

implements_module("COM-1852")


# An allowlist deliberately excludes telemetry, heartbeats, profiles and snapshots.
USEFUL_KINDS = frozenset(
    {
        "run/start",
        "run/end",
        "run/transcript",
        "delegation/start",
        "delegation/end",
        "element/changed",
        "task/failed",
        "task/merge",
        "task/attributed",
        "gate/decision",
        "status/transition",
        "delivery/note",
        "memory/write",
    }
)


@dataclass(frozen=True)
class EpisodicPolicy:
    enabled: bool = True
    indexed_kinds: frozenset[str] = USEFUL_KINDS
    payload_max_chars: int = 2000
    retention_days: int = 30
    max_bytes: int = 128 * 1024 * 1024
    daily_growth_bytes: int = 40_000_000

    @classmethod
    def load(cls, project_path: Path) -> EpisodicPolicy:
        from src.memory import _load_memory_config

        config = _load_memory_config(project_path)
        limits = config.get("episodic_limits", {})
        values: dict[str, Any] = {}
        for key in (
            "payload_max_chars",
            "retention_days",
            "max_bytes",
            "daily_growth_bytes",
        ):
            if key in limits:
                values[key] = int(limits[key])
                if values[key] <= 0:
                    raise ValueError(f"memory.episodic_limits.{key} must be positive")
        # Even an operator override cannot remove the daily growth guard.
        values["daily_growth_bytes"] = min(
            values.get("daily_growth_bytes", 40_000_000), 49_000_000
        )
        if "indexed_kinds" in limits:
            values["indexed_kinds"] = frozenset(limits["indexed_kinds"]) & USEFUL_KINDS
        return cls(
            enabled=(
                config.get("episodic", True) is True
                and config.get("backend", "file") == "file"
                and os.environ.get("SPEC_EDITOR_MEMORY", "").strip() != "0"
            ),
            **values,
        )

    def cutoff(self, now: datetime) -> str:
        return (now - timedelta(days=self.retention_days)).isoformat()


@implements("COM-1852")
def select_indexed_events(
    events: list[JournalEvent], policy: EpisodicPolicy, now: datetime
):
    """Yield useful, recent events and bounded payload text."""
    cutoff = policy.cutoff(now)
    for event in events:
        if event.kind not in policy.indexed_kinds or event.ts < cutoff:
            continue
        payload = json.dumps(
            event.payload, ensure_ascii=False, sort_keys=True, default=str
        )
        yield event, payload[: policy.payload_max_chars]
