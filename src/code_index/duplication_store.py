"""Persistent idempotent duplication findings and metrics history store.

Implements COM-3067 (idempotent finding upsert linked to elements and code
places) and COM-3068 (timestamped time-series recording of duplication metrics).
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timezone
from pathlib import Path
from typing import Any

from src.storage.atomic_write import atomic_write_text
from src.tracing import implements, implements_module

implements_module("COM-3067", "COM-3068")

_STORE_DIR = Path(".spec-editor") / "duplication"
_FINDINGS_FILE = "findings.json"
_METRICS_FILE = "metrics_history.json"
DUPLICATION_METRICS_KIND = "duplication/metrics"


def _now_iso() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _stable_group_key(group: dict[str, Any]) -> str:
    explicit = str(group.get("group_id") or "").strip()
    if explicit:
        return explicit
    kind = str(group.get("kind") or "unknown")
    elements = sorted(str(e) for e in (group.get("elements") or []))
    places = sorted(
        f"{p.get('file', '')}:{p.get('start_line', 0)}-{p.get('end_line', 0)}"
        for p in (group.get("places") or [])
        if isinstance(p, dict)
    )
    raw = f"{kind}|{','.join(elements)}|{','.join(places)}"
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]
    return f"dup-{kind}-{digest}"


def _finding_id_for_group(group_id: str) -> str:
    digest = hashlib.sha256(group_id.encode("utf-8")).hexdigest()[:8].upper()
    return f"DUP-{digest}"


def _normalize_places(raw_places: Any) -> list[dict[str, Any]]:
    seen: set[tuple[str, int, int]] = set()
    places: list[dict[str, Any]] = []
    if not isinstance(raw_places, list):
        return places
    for item in raw_places:
        if not isinstance(item, dict):
            continue
        file_path = str(item.get("file") or "").strip().replace("\\", "/").lstrip("./")
        if not file_path:
            continue
        start_line = int(item.get("start_line") or 1)
        end_line = int(item.get("end_line") or start_line)
        key = (file_path, start_line, end_line)
        if key not in seen:
            seen.add(key)
            places.append(
                {
                    "file": file_path,
                    "start_line": start_line,
                    "end_line": end_line,
                }
            )
    places.sort(key=lambda p: (p["file"], p["start_line"], p["end_line"]))
    return places


def has_persisted_findings(project_path: Path) -> bool:
    """Return True when the duplication findings store file exists on disk."""
    return (Path(project_path) / _STORE_DIR / _FINDINGS_FILE).is_file()


def load_duplication_findings(project_path: Path) -> list[dict[str, Any]]:
    """Load persisted duplication findings for ``project_path``."""
    target = Path(project_path) / _STORE_DIR / _FINDINGS_FILE
    if not target.is_file():
        return []
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if isinstance(data, list):
        return [item for item in data if isinstance(item, dict)]
    if isinstance(data, dict) and isinstance(data.get("findings"), list):
        return [item for item in data["findings"] if isinstance(item, dict)]
    return []


@implements("COM-3067")
def upsert_duplication_findings(
    project_path: Path, groups: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Upsert one idempotent finding per duplication group.

    Matches existing findings by stable ``group_id``, updating linked
    ``elements``, ``places``, ``kind``, ``title``, and ``conflict`` in place
    without creating duplicate findings on repeated runs.
    """
    existing = load_duplication_findings(project_path)
    by_group_id: dict[str, dict[str, Any]] = {}
    for item in existing:
        gid = str(item.get("group_id") or "").strip()
        if gid:
            by_group_id[gid] = dict(item)

    now = _now_iso()
    for group in groups:
        if not isinstance(group, dict):
            continue
        gid = _stable_group_key(group)
        elements = sorted({str(e) for e in (group.get("elements") or []) if str(e)})
        places = _normalize_places(group.get("places"))
        conflict = bool(group.get("conflict", False))
        kind = str(group.get("kind") or "code_block")
        title = str(group.get("title") or gid)

        prev = by_group_id.get(gid)
        if prev is not None:
            prev["kind"] = kind
            prev["title"] = title
            prev["conflict"] = conflict
            prev["elements"] = elements
            prev["places"] = places
            prev["updated_at"] = now
            if "line_count" in group:
                prev["line_count"] = int(group["line_count"])
        else:
            record: dict[str, Any] = {
                "finding_id": _finding_id_for_group(gid),
                "group_id": gid,
                "kind": kind,
                "title": title,
                "conflict": conflict,
                "elements": elements,
                "places": places,
                "first_seen": now,
                "updated_at": now,
            }
            if "line_count" in group:
                record["line_count"] = int(group["line_count"])
            by_group_id[gid] = record

    findings = sorted(by_group_id.values(), key=lambda f: str(f.get("group_id", "")))
    target = Path(project_path) / _STORE_DIR / _FINDINGS_FILE
    target.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(target, json.dumps(findings, indent=2, sort_keys=True))
    return findings


def load_duplication_metrics_history(project_path: Path) -> list[dict[str, Any]]:
    """Load recorded duplication metrics snapshots for ``project_path``."""
    target = Path(project_path) / _STORE_DIR / _METRICS_FILE
    if not target.is_file():
        return []
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if isinstance(data, list):
        return [item for item in data if isinstance(item, dict)]
    return []


@implements("COM-3068")
def record_duplication_metrics(
    project_path: Path, summary: dict[str, Any]
) -> dict[str, Any]:
    """Append a timestamped snapshot of the three duplication numbers."""
    history = load_duplication_metrics_history(project_path)
    snapshot: dict[str, Any] = {
        "ts": _now_iso(),
        "code_duplication_share": float(summary.get("code_duplication_share", 0.0)),
        "duplicated_rules_count": int(summary.get("duplicated_rules_count", 0)),
        "conflicts_count": int(summary.get("conflicts_count", 0)),
        "by_module": dict(summary.get("by_module") or {}),
    }
    history.append(snapshot)
    target = Path(project_path) / _STORE_DIR / _METRICS_FILE
    target.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(target, json.dumps(history, indent=2, sort_keys=True))
    try:
        from src.journal.models import JournalEvent
        from src.journal.store import append_event

        append_event(
            project_path,
            JournalEvent(
                seq=1,
                ts=snapshot["ts"],
                kind=DUPLICATION_METRICS_KIND,
                elements=[],
                payload=snapshot,
            ),
        )
    except Exception:
        pass
    return snapshot
