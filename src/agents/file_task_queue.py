"""Decoupled in-core file-backed task queue for solo single-shot execution.

Stores queued, in-progress, completed, and failed tasks as JSON files in a
local directory with atomic writes. Uses zero Redis and zero background
daemons.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from src.tracing import implements, implements_module

implements_module("COM-3204")

__all__ = ["FileTaskQueue"]

_VALID_STATUSES = frozenset({"queued", "in_progress", "completed", "failed"})


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _safe_filename(task_id: str) -> str:
    cleaned = "".join(
        ch if (ch.isalnum() or ch in ("-", "_", ".")) else "_" for ch in task_id
    )
    if not cleaned or cleaned in {".", ".."}:
        raise ValueError(f"Invalid task_id: {task_id!r}")
    return f"{cleaned}.json"


@implements("COM-3204")
class FileTaskQueue:
    """In-core local file-backed task queue with zero Redis and zero daemons."""

    backend: str = "file"
    uses_redis: bool = False
    uses_daemons: bool = False

    def __init__(self, queue_dir: str | Path) -> None:
        self.queue_dir = Path(queue_dir)
        self.queue_dir.mkdir(parents=True, exist_ok=True)
        self._seq = self._initial_seq()

    def _initial_seq(self) -> int:
        max_seq = 0
        for path in self.queue_dir.glob("*.json"):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                seq = int(data.get("seq", 0))
                if seq > max_seq:
                    max_seq = seq
            except (OSError, ValueError, TypeError):
                continue
        return max_seq

    def _task_path(self, task_id: str) -> Path:
        return self.queue_dir / _safe_filename(task_id)

    def _write_record(self, record: dict[str, Any]) -> None:
        from src.storage.atomic_write import atomic_write_text

        target = self._task_path(record["task_id"])
        payload = json.dumps(record, ensure_ascii=False, indent=2, sort_keys=True)
        atomic_write_text(target, payload)

    def _read_record(self, path: Path) -> dict[str, Any] | None:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) else None

    def push(
        self,
        task_id: str,
        role: str,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Enqueue a task if not already present in queued or in_progress state."""
        existing = self.get(task_id)
        if existing is not None and existing.get("status") in {"queued", "in_progress"}:
            return existing

        self._seq += 1
        now = _utc_now_iso()
        record: dict[str, Any] = {
            "task_id": task_id,
            "role": role,
            "status": "queued",
            "seq": self._seq,
            "payload": dict(payload or {}),
            "result": None,
            "error": None,
            "created_at": now,
            "updated_at": now,
        }
        self._write_record(record)
        return record

    def pop(self, role: str | None = None) -> dict[str, Any] | None:
        """Claim the oldest queued task (optionally filtered by role) in-process."""
        candidates = self.list_tasks(status="queued", role=role)
        if not candidates:
            return None
        chosen = dict(candidates[0])
        chosen["status"] = "in_progress"
        chosen["updated_at"] = _utc_now_iso()
        self._write_record(chosen)
        return chosen

    def complete(
        self,
        task_id: str,
        result: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Mark a task completed with an optional result payload."""
        record = self.get(task_id)
        if record is None:
            raise KeyError(f"Task not found: {task_id}")
        record["status"] = "completed"
        record["result"] = result
        record["error"] = None
        record["updated_at"] = _utc_now_iso()
        self._write_record(record)
        return record

    mark_completed = complete

    def fail(self, task_id: str, error: str) -> dict[str, Any]:
        """Mark a task failed with an error message."""
        record = self.get(task_id)
        if record is None:
            raise KeyError(f"Task not found: {task_id}")
        record["status"] = "failed"
        record["error"] = error
        record["updated_at"] = _utc_now_iso()
        self._write_record(record)
        return record

    def get(self, task_id: str) -> dict[str, Any] | None:
        """Return a task record by id, or None if absent."""
        path = self._task_path(task_id)
        if not path.is_file():
            return None
        return self._read_record(path)

    def list_tasks(
        self,
        *,
        status: str | None = None,
        role: str | None = None,
    ) -> list[dict[str, Any]]:
        """List tasks ordered by enqueue sequence, optionally filtered."""
        if status is not None and status not in _VALID_STATUSES:
            raise ValueError(f"Unknown task status: {status!r}")
        records: list[dict[str, Any]] = []
        for path in self.queue_dir.glob("*.json"):
            rec = self._read_record(path)
            if rec is None:
                continue
            if status is not None and rec.get("status") != status:
                continue
            if role is not None and rec.get("role") != role:
                continue
            records.append(rec)
        records.sort(key=lambda r: (int(r.get("seq", 0)), str(r.get("task_id", ""))))
        return records

    def pending_count(self) -> int:
        """Return count of tasks currently queued."""
        return len(self.list_tasks(status="queued"))
