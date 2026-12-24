"""Operation observations used to derive live evidence."""

from datetime import UTC, datetime

from src.journal.models import JournalEvent
from src.tracing import implements, implements_module

implements_module("COM-2397", "COM-2399", "COM-2553")

#: Model attributes this build removed, each with the migration that deletes it.
REMOVED_ATTRIBUTES = {"live_signal": "migrate_live_evidence"}


def timestamp(value: str | datetime) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


@implements("COM-2553", "COM-2423.stamp_event_origin", silent=True)
def read_operation_history(project_path, element_id: str) -> list[JournalEvent]:
    """Read live operation ends from the journal and host observation store."""
    from src.journal.reader import JournalReader
    from src.mcp.runtime_tools import query_runtime

    history = [
        event
        for event in JournalReader(project_path).iter_events(
            kinds=["op/finished", "op/failed"],
            element=element_id,
        )
        if event.payload.get("origin") == "live"
    ]
    # Operator hotfix 23.11 (SRC-BUG-1786, COM-2660): paging through an element's whole
    # history inside the watcher held the engine sweep for minutes (COM-1842 has 123 001
    # live op/finished events; stall capture 15:35 MSK). The verdict needs the newest live
    # ends and the median interval of recent calls, so only the newest page of each end
    # kind is read.
    seen_seqs: set[int] = set()
    for end_kind in ("op/finished", "op/failed"):
        result = query_runtime(
            project_path, element=element_id, event=end_kind, limit=500
        )
        if result.get("error"):
            raise ValueError(f"live operations store unavailable: {result['error']}")
        for row in result.get("events", []):
            if row.get("seq") in seen_seqs:
                continue
            seen_seqs.add(row.get("seq"))
            if (
                row.get("origin") != "live"
                or row.get("element_id") != element_id
                or row.get("event")
                not in {
                    "op/finished",
                    "op/failed",
                }
            ):
                continue
            raw = row.get("payload") or {}
            payload = {
                **raw,
                "host": row.get("host"),
                "operation": row.get("operation"),
                "origin": row["origin"],
                "outcome": row.get("outcome"),
                "_observation_store": "operations",
            }
            history.append(
                JournalEvent(
                    seq=row["seq"],
                    ts=row["ts"],
                    kind=row["event"],
                    run_id=row.get("run_id"),
                    elements=[element_id],
                    env="live",
                    payload=payload,
                )
            )
    return history


@implements("COM-2553", "REQ-010")
def migrate_live_evidence(project_path, *, dry_run=False):
    """Explicitly remove obsolete model declarations and journal the migration."""
    from pathlib import Path

    import frontmatter

    from src.journal.writer import JournalWriter
    from src.storage.atomic_write import atomic_write_bytes

    root = Path(project_path)
    changes = []
    for path in sorted((root / "aspects").glob("**/*.md")):
        if "live_signal" not in frontmatter.load(path).metadata:
            continue
        changes.append(path.relative_to(root).as_posix())
        if dry_run:
            continue
        # Delete only the key's lines (the key line and its indented/list
        # continuation lines) inside the front matter; every other byte stays.
        lines = path.read_bytes().splitlines(keepends=True)
        end = next(i for i in range(1, len(lines)) if lines[i].strip() == b"---")
        kept, skipping = [lines[0]], False
        for i, line in enumerate(lines[1:], 1):
            if i < end:
                if line.startswith(b"live_signal:"):
                    skipping = True
                    continue
                if skipping and (line[:1] in (b" ", b"\t") or line.startswith(b"- ")):
                    continue
                skipping = False
            kept.append(line)
        atomic_write_bytes(path, b"".join(kept))
    if changes and not dry_run:
        JournalWriter(root).append("model/live-evidence-migrated", {"files": changes})
    return changes
