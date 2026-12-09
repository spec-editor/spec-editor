"""Owner question push -- one LifecycleEvent through the chat channel router."""

from __future__ import annotations

import asyncio
import fcntl
import json
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from src.tracing import implements, implements_module

implements_module("COM-2435", "COM-2436", "COM-2437")


#: Repeated owner questions of one subject push once within this window;
#: a channel overrides it with ``response.dedup_window_seconds``.
DEFAULT_DEDUP_WINDOW_SECONDS = 3600

_STATE_FILE = "owner_push.json"
_NO_CHANNEL_KEY = "_no_chat_channel_finding"


def _load_state(path: Path) -> dict[str, Any]:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


@contextmanager
def _locked_state(project_path: Path) -> Iterator[dict[str, Any]]:
    """Read-modify-write the push state under an exclusive file lock."""
    path = project_path / _STATE_FILE
    with open(path.with_name(f".{_STATE_FILE}.lock"), "a+") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        try:
            state = _load_state(path)
            yield state
            path.write_text(json.dumps(state))
        finally:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def _chat_channels(project_path: Path) -> list[dict[str, Any]]:
    from src.channels.plugin import ChannelPlugin

    configs = ChannelPlugin._load_channel_configs(str(project_path)) or []
    return [
        raw for raw in configs if raw.get("kind") == "chat" and raw.get("enabled", True)
    ]


def _channel_id(raw: dict[str, Any]) -> str:
    return f"{raw['type']}:{raw['name']}" if raw.get("name") else raw["type"]


def _dedup_window(raw: dict[str, Any]) -> float:
    return float(
        raw.get("response", {}).get(
            "dedup_window_seconds", DEFAULT_DEDUP_WINDOW_SECONDS
        )
    )


async def _routed(
    project_path: Path, channels: list[dict[str, Any]], event: Any
) -> list[dict[str, Any]]:
    """Channels the router decides to push ``event`` to."""
    from src.channels.router import ChannelRouter

    decisions = await ChannelRouter(str(project_path)).route([event], channels)
    by_id = {_channel_id(c): c for c in channels}
    return [by_id[d.channel_id] for d in decisions if d.action == "push"]


async def _push_one(project_path: Path, raw: dict[str, Any], event: Any) -> bool:
    """``ChatChannel.push`` on one channel; a failure is ``False``."""
    from src.channels import create_channel
    from src.channels.models import ChannelConfig

    try:
        channel = create_channel(ChannelConfig(**raw), project_path=str(project_path))
        return channel is not None and bool(await channel.push(event))
    except Exception:
        return False


async def _push_all(
    project_path: Path, channels: list[dict[str, Any]], event: Any
) -> int:
    pushed = 0
    for raw in await _routed(project_path, channels, event):
        pushed += await _push_one(project_path, raw, event)
    return pushed


@implements("COM-2436.suppress_repeated_owner_push")
async def _push_deduplicated(
    project_path: Path, channels: list[dict[str, Any]], event: Any, subject: str
) -> str:
    """Push ``event`` to each routed channel outside its dedup window."""
    targets = await _routed(project_path, channels, event)
    if not targets:
        return "filtered"
    now = time.time()
    with _locked_state(project_path) as state:
        due = [
            raw
            for raw in targets
            if now - float(state.get(f"{_channel_id(raw)}|{subject}", float("-inf")))
            >= _dedup_window(raw)
        ]
        for raw in due:
            state[f"{_channel_id(raw)}|{subject}"] = now
    if not due:
        return "suppressed"

    results = [await _push_one(project_path, raw, event) for raw in due]
    failed = [raw for raw, ok in zip(due, results, strict=True) if not ok]
    if failed:
        # A failed channel retries on the next ask; the others keep their window.
        with _locked_state(project_path) as state:
            for raw in failed:
                key = f"{_channel_id(raw)}|{subject}"
                if state.get(key) == now:
                    del state[key]
    return "pushed" if any(results) else "failed"


def _run(coro: Any) -> Any:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


def _emit_no_channel_finding(project_path: Path, question_id: str) -> None:
    from src.tracing import emit_op_event

    emit_op_event(
        "owner_push/no-chat-channel",
        "warning",
        "no chat channel is configured: owner questions stay in the Inbox only",
        {"question_id": question_id},
        project_path=str(project_path),
        element_id="COM-2436",
        operation="suppress_repeated_owner_push",
        delivery=True,
        outcome="empty",
    )


@implements("COM-2437.push_gate_notification")
def push_lifecycle_event(
    project_path: Path,
    event_type: str,
    element_id: str,
    message: str,
    severity: str = "info",
    metadata: dict[str, Any] | None = None,
) -> bool:
    """Push one LifecycleEvent through the chat channels; never raises.

    The gate and loop-topology notifications go through the same router and
    ``ChatChannel.push`` as owner questions.


    """
    try:
        from src.channels.models import LifecycleEvent

        project_path = Path(project_path)
        channels = _chat_channels(project_path)
        if not channels:
            return False
        event = LifecycleEvent(
            event_type=event_type,
            element_id=element_id,
            message=message,
            severity=severity,
            metadata=metadata or {},
            timestamp=datetime.now(UTC).isoformat(),
        )
        return _run(_push_all(project_path, channels, event)) > 0
    except Exception:
        return False


@implements("COM-2435.push_owner_question", "COM-2436.suppress_repeated_owner_push")
def push_owner_question(project_path: Path, question: Any) -> str:
    """Push one owner question as a LifecycleEvent; never raises.

    Returns ``pushed``, ``suppressed`` (same subject inside every routed
    channel's dedup window), ``filtered`` (the router pushes to no channel),
    ``inbox_only`` (no chat channel configured) or ``failed``.



    """
    try:
        from src.agents.questions import normalize_question_text
        from src.channels.models import LifecycleEvent

        project_path = Path(project_path)
        channels = _chat_channels(project_path)

        if not channels:
            with _locked_state(project_path) as state:
                first = not state.get(_NO_CHANNEL_KEY)
                if first:
                    state[_NO_CHANNEL_KEY] = datetime.now(UTC).isoformat()
            if first:
                _emit_no_channel_finding(project_path, question.id)
            return "inbox_only"

        subject = (
            f"{question.source}|"
            f"{question.context.get('kind') or normalize_question_text(question.question)}"
        )
        link = f"/?view=inbox&element={question.id}"
        lines = question.question.strip().splitlines()
        event = LifecycleEvent(
            event_type="owner_question",
            element_id=question.id,
            message=f"{lines[0][:200] if lines else question.id} -- {link}",
            severity="info",
            metadata={"inbox_link": link},
            timestamp=datetime.now(UTC).isoformat(),
        )
        return _run(_push_deduplicated(project_path, channels, event, subject))
    except Exception:
        return "failed"
