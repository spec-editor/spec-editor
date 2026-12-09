"""Version chain check of MOD-004: file text vs. the last recorded version.



Every element write emits element/changed with ``before_hash`` and
``after_hash``; the before_hash of an event must equal the after_hash of the
previous event of the same element. This module only reads: it rewrites no
file, and the next normal write of an element re-bases its chain.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from src.storage.content_store import ContentStore
from src.tracing import implements, implements_module

implements_module("COM-1603")


def find_chain_breaks(events: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Breaks in an oldest-first element/changed stream, one dict per break.

    A break is a before_hash differing from the previous after_hash of the
    same element; the first event of an element has nothing to compare and
    foreign writes (``payload.foreign``, SRC-BUG-624) are excluded. Each break
    names the element, the writer (``caused_by``) and the ``reason``.
    """
    last_after: dict[str, str | None] = {}
    breaks: list[dict[str, Any]] = []
    for event in events:
        if event.get("kind") != "element/changed":
            continue
        payload = event.get("payload") or {}
        element_id = payload.get("element_id")
        if not element_id or payload.get("foreign"):
            continue
        if (
            element_id in last_after
            and payload.get("before_hash") != last_after[element_id]
        ):
            breaks.append(
                {
                    "element_id": element_id,
                    "writer": payload.get("caused_by") or event.get("run_id"),
                    "reason": payload.get("reason") or "write",
                    "seq": event.get("seq"),
                }
            )
        last_after[element_id] = payload.get("after_hash")
    return breaks


def chain_breaks_kpi(events: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """The daily KPI ``chain_breaks``: the count plus the incident subjects."""
    breaks = find_chain_breaks(events)
    return {"kpi": "chain_breaks", "value": len(breaks), "incidents": breaks}


def check_version_chain(
    project_path: str | Path, aspects_path: str | Path, events: Iterable[dict[str, Any]]
) -> dict[str, Any]:
    """List the elements whose file differs from their last recorded version
    and the chain breaks grouped by reason. Rewrites nothing."""
    events = list(events)
    last_after: dict[str, str | None] = {}
    for event in events:
        payload = event.get("payload") or {}
        if event.get("kind") == "element/changed" and payload.get("element_id"):
            last_after[payload["element_id"]] = payload.get("after_hash")
    paths: dict[str, str] = {}
    for event in events:
        payload = event.get("payload") or {}
        if event.get("kind") == "element/changed" and payload.get("path"):
            paths[payload["element_id"]] = payload["path"]
    differing = []
    for element_id, after_hash in sorted(last_after.items()):
        path = Path(aspects_path) / paths.get(element_id, "")
        if not paths.get(element_id) or not path.is_file():
            continue
        if ContentStore.hash_of(path.read_text(encoding="utf-8")) != after_hash:
            differing.append(element_id)
    by_reason: dict[str, int] = defaultdict(int)
    for item in find_chain_breaks(events):
        by_reason[item["reason"]] += 1
    return {"differing": differing, "chain_breaks_by_reason": dict(by_reason)}


CHAIN_BREAK_KIND = "ops/chain-break"
CHAIN_BREAKS_DAILY_KIND = "ops/chain-breaks-daily"
_REPORTED_FILE = Path("runtime") / "chain_breaks_reported.json"


def _load_reported(project_path: str | Path) -> set[tuple[str, Any]]:
    import json

    try:
        raw = json.loads(
            (Path(project_path) / _REPORTED_FILE).read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        return set()
    return {(str(item[0]), item[1]) for item in raw}


def _save_reported(project_path: str | Path, reported: set[tuple[str, Any]]) -> None:
    import json

    path = Path(project_path) / _REPORTED_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(sorted(reported, key=repr)), encoding="utf-8")
    tmp.replace(path)


@implements("COM-1603", note="COM-1649")
def report_chain_breaks(
    project_path: str | Path, *, now: Any = None, run_id: str | None = None
) -> dict[str, Any]:
    """Ops tick: journal the daily KPI ``chain_breaks`` over the last day of
    element/changed events and raise one incident per break naming the
    element and the writer. An event whose after_hash has no blob is a
    foreign write (SRC-BUG-624) and is excluded. Each (element_id, seq) pair
    is journaled once: the reported set is persisted in the Ops state.


    """
    from datetime import UTC, datetime, timedelta

    from src.journal.reader import JournalReader
    from src.tracing import emit_op_event

    moment = now or datetime.now(UTC)
    since = (
        (moment - timedelta(days=1)).astimezone(UTC).isoformat().replace("+00:00", "Z")
    )
    blobs = ContentStore(project_path, subdir="blobs")
    events = []
    for ev in JournalReader(Path(project_path)).iter_events(
        kinds=["element/changed"], since_ts=since
    ):
        payload = dict(ev.payload or {})
        sha = payload.get("after_hash")
        if not sha or not blobs.exists(sha):
            payload["foreign"] = True
        events.append(
            {"kind": ev.kind, "seq": ev.seq, "run_id": ev.run_id, "payload": payload}
        )
    kpi = chain_breaks_kpi(events)
    reported = _load_reported(project_path)
    fresh = [i for i in kpi["incidents"] if (i["element_id"], i["seq"]) not in reported]
    for incident in fresh:
        emit_op_event(
            CHAIN_BREAK_KIND,
            "warn",
            CHAIN_BREAK_KIND,
            incident,
            project_path=Path(project_path),
            run_id=run_id,
            agent="ops",
            elements=[incident["element_id"]],
            element_id="COM-1603",
            delivery=True,
            operation="report_chain_breaks",
        )
    if fresh:
        _save_reported(
            project_path, reported | {(i["element_id"], i["seq"]) for i in fresh}
        )
    emit_op_event(
        CHAIN_BREAKS_DAILY_KIND,
        "info",
        CHAIN_BREAKS_DAILY_KIND,
        {"chain_breaks": kpi["value"]},
        project_path=Path(project_path),
        run_id=run_id,
        agent="ops",
        element_id="COM-1603",
        delivery=True,
        operation="report_chain_breaks",
        outcome="ok",
    )
    return kpi
