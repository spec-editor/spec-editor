"""Mirror a pulled chat/tracker channel item into ``sources_raw/``.

Split out of ``src/channels/sync.py``: the rest of that module
(``sync_external_channels``, lifecycle-event buffering/routing, ...)
is plugin-owned ops-loop orchestration, but these two functions are
used by the core ``spec-editor analyze --channel`` command
(``src/cli/commands_ingest.py``) too — pulling a requirement-bearing chat
message or tracker card into the existing ``sources_raw/`` ->
``analyze`` ingestion flow is a core, requirements-model concern, not
an ops one. The plugin's own ``_pull_and_publish`` (the inbound half of
``sync_external_channels``) imports these back from here.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from src.tracing import implements


def mirror_chat_item_to_sources_raw(
    project_path: str | Path, channel_id: str, item: Any
) -> None:
    """Write one ``ChatItem`` as a ``sources_raw/`` Markdown file, in the
    same shape :class:`src.ingestion.telegram_hook.MessageProcessor`
    already writes (``msg_<epoch>_<message_id>.md`` with a small header +
    body) so :class:`~src.ingestion.preprocessor.SourcePreprocessor` picks
    it up unmodified.
    """
    raw_dir = Path(project_path) / "sources_raw"
    raw_dir.mkdir(parents=True, exist_ok=True)

    ts = int(time.time())
    message_id = getattr(item, "message_id", "") or "0"
    safe_id = "".join(c if c.isalnum() or c in "-_" else "_" for c in str(message_id))
    filename = f"msg_{ts}_{safe_id}.md"
    path = raw_dir / filename
    # Avoid clobbering same-second pulls of distinct items.
    n = 1
    while path.exists():
        path = raw_dir / f"msg_{ts}_{safe_id}_{n}.md"
        n += 1

    content = (
        f"# Channel message ({channel_id})\n\n"
        f"**channel:** {channel_id}\n"
        f"**sender:** {getattr(item, 'sender', '')}\n"
        f"**chat_id:** {getattr(item, 'chat_id', '')}\n"
        f"**message_id:** {message_id}\n"
        f"**timestamp:** {getattr(item, 'timestamp', '')}\n\n"
        f"{getattr(item, 'text', '')}\n"
    )
    path.write_text(content, encoding="utf-8")


def mirror_tracker_item_to_sources_raw(
    project_path: str | Path, channel_id: str, item: Any
) -> None:
    """Write one ``TrackerItem`` as a ``sources_raw/`` Markdown file
    (``card_<epoch>_<item_id>.md``) — same idea as chat mirroring, so a
    pulled Jira/Trello/Plankanban card flows through the existing
    ``sources_raw/`` -> ``analyze`` ingestion pipeline like any other raw
    text source.
    """
    raw_dir = Path(project_path) / "sources_raw"
    raw_dir.mkdir(parents=True, exist_ok=True)

    ts = int(time.time())
    item_id = getattr(item, "id", "") or "0"
    safe_id = "".join(c if c.isalnum() or c in "-_" else "_" for c in str(item_id))
    filename = f"card_{ts}_{safe_id}.md"
    path = raw_dir / filename
    n = 1
    while path.exists():
        path = raw_dir / f"card_{ts}_{safe_id}_{n}.md"
        n += 1

    content = (
        f"# {getattr(item, 'title', '') or item_id}\n\n"
        f"**channel:** {channel_id}\n"
        f"**id:** {item_id}\n"
        f"**status:** {getattr(item, 'status', '')}\n\n"
        f"{getattr(item, 'description', '')}\n"
    )
    path.write_text(content, encoding="utf-8")


@implements("COM-3223")
def ingest_local_widget_capture(
    project_path: str | Path,
    payload: dict[str, Any],
    *,
    local: dict[str, Any] | None = None,
    plugins: list[Any] | None = None,
    endpoint: str = "http://127.0.0.1:8765",
) -> Path:
    """Write a local widget capture payload into ``sources_raw/`` in ``local`` mode."""
    from src.modules import (
        LOCAL_WIDGET_BRIDGE_IMPL,
        WIDGET_BRIDGE_POINT,
        ModuleChoiceError,
        resolve_widget_bridge_mode,
    )

    mode = resolve_widget_bridge_mode(project_path, local=local, plugins=plugins)
    if mode != LOCAL_WIDGET_BRIDGE_IMPL:
        raise ModuleChoiceError(
            f"modules.{WIDGET_BRIDGE_POINT}: local capture ingestion requires "
            f"'{LOCAL_WIDGET_BRIDGE_IMPL}', got '{mode}'"
        )

    raw_dir = Path(project_path) / "sources_raw"
    raw_dir.mkdir(parents=True, exist_ok=True)

    ts = int(time.time())
    capture_id = str(payload.get("id") or payload.get("capture_id") or "0")
    safe_id = "".join(c if c.isalnum() or c in "-_" else "_" for c in capture_id)
    filename = f"widget_{ts}_{safe_id}.md"
    path = raw_dir / filename
    n = 1
    while path.exists():
        path = raw_dir / f"widget_{ts}_{safe_id}_{n}.md"
        n += 1

    title = str(payload.get("title") or f"Widget capture ({capture_id})")
    body = str(
        payload.get("text")
        or payload.get("message")
        or payload.get("description")
        or payload.get("comment")
        or ""
    )
    page_url = str(payload.get("url") or payload.get("page_url") or "")
    component = str(payload.get("component") or payload.get("selector") or "")
    timestamp = str(payload.get("timestamp") or "")

    content = (
        f"# {title}\n\n"
        f"**mode:** {mode}\n"
        f"**endpoint:** {endpoint}\n"
        f"**capture_id:** {capture_id}\n"
        f"**url:** {page_url}\n"
        f"**component:** {component}\n"
        f"**timestamp:** {timestamp}\n\n"
        f"{body}\n"
    )
    path.write_text(content, encoding="utf-8")
    return path
