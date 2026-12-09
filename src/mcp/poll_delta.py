"""Cursor-scoped poll snapshots and JSON path changes."""

import asyncio
import json
import re
from collections import OrderedDict
from collections.abc import Callable
from copy import deepcopy
from difflib import SequenceMatcher
from hashlib import sha256
from threading import Lock
from typing import Any

from src.tracing import implements, implements_module

implements_module("REQ-393")


_snapshots: OrderedDict[tuple[str, str], Any] = OrderedDict()
_lock = Lock()
_MAX_SNAPSHOTS = 256


def _changes(before: Any, after: Any, path: list | None = None) -> list[dict]:
    """Describe additions, removals and replacements without unchanged fields."""
    path = path or []
    if type(before) is not type(after):
        return [{"path": path, "value": after}]
    if isinstance(after, dict):
        changes = [
            {"path": [*path, key], "remove": True} for key in before if key not in after
        ]
        for key, value in after.items():
            changes.extend(
                _changes(before[key], value, [*path, key])
                if key in before
                else [{"path": [*path, key], "value": value}]
            )
        return changes
    if isinstance(after, list):
        # Match tree rows by identity so inserting/removing one row does not
        # resend all subsequent rows merely because their indexes moved.
        rows = before + after
        identity = next(
            (
                key
                for key in ("id", "aspect")
                if rows
                and all(
                    isinstance(row, dict) and isinstance(row.get(key), str)
                    for row in rows
                )
            ),
            None,
        )
        if identity:
            changes = []
            matcher = SequenceMatcher(
                a=[row[identity] for row in before],
                b=[row[identity] for row in after],
                autojunk=False,
            )
            for tag, start, end, new_start, new_end in reversed(matcher.get_opcodes()):
                if tag == "equal":
                    for index, new_index in zip(
                        range(start, end), range(new_start, new_end)
                    ):
                        changes.extend(
                            _changes(before[index], after[new_index], [*path, index])
                        )
                else:
                    changes.extend(
                        {"path": [*path, index], "remove": True}
                        for index in range(end - 1, start - 1, -1)
                    )
                    changes.extend(
                        {"path": [*path, start], "value": after[index], "insert": True}
                        for index in range(new_end - 1, new_start - 1, -1)
                    )
            return changes
        changes = []
        for index in range(min(len(before), len(after))):
            changes.extend(_changes(before[index], after[index], [*path, index]))
        changes.extend(
            {"path": [*path, index], "remove": True}
            for index in range(len(before) - 1, len(after) - 1, -1)
        )
        changes.extend(
            {"path": [*path, index], "value": after[index]}
            for index in range(len(before), len(after))
        )
        return changes
    return [] if before == after else [{"path": path, "value": after}]


@implements("REQ-393")
def delta_poll(project: str, tool: str, kwargs: dict, answer: Callable) -> Any:
    """Remember precisely the answer identified by each poll's cursor.


    Initial reads carry a cursor; subsequent reads return only JSON path
    changes, or {}. Unknown cursors fail explicitly instead of sending a tree.
    Snapshots are immutable and scoped to project, tool and read arguments.
    """
    args = dict(kwargs)
    polling = args.pop("poll", False)
    cursor = args.pop("poll_cursor", None)
    if not polling:
        return answer(args)
    scope = json.dumps([project, tool, args], sort_keys=True)
    previous = None
    if cursor is not None:
        with _lock:
            key = (scope, cursor)
            if key not in _snapshots:
                return {
                    "error": "Unknown poll cursor; open the screen again to start a new read"
                }
            previous = _snapshots[key]
            _snapshots.move_to_end(key)

    current = answer(args)
    if asyncio.iscoroutine(current):
        current = asyncio.run(current)
    current = deepcopy(current)
    if (
        not isinstance(current, dict)
        or current.get("error")
        or current.get("status") == "error"
    ):
        return current
    # Wall-clock response metadata is not a change to pipeline state.
    if tool == "pipeline_status":
        current.pop("generated_at", None)
        # The elapsed seconds tick with the clock; step_started_at stays.
        lifecycle = current.get("lifecycle")
        if isinstance(lifecycle, dict):
            lifecycle.pop("step_elapsed_s", None)
    if tool == "projection_get" and args.get("key") == "delivery_state":
        # Unrelated journal events advance the fold, without changing delivery.
        current.pop("last_seq", None)
        current.get("state", {}).pop("last_seq", None)
    changes = _changes(previous, current) if previous is not None else None
    if changes == []:
        return {}
    # The cursor names its read too, so ``holds_answer_cursor`` is exact.
    token = sha256((scope + json.dumps(current, sort_keys=True)).encode()).hexdigest()
    with _lock:
        _snapshots[(scope, token)] = current
        _snapshots.move_to_end((scope, token))
        while len(_snapshots) > _MAX_SNAPSHOTS:
            _snapshots.popitem(last=False)
    return {
        "poll_cursor": token,
        **(current if changes is None else {"changes": changes}),
    }


@implements("REQ-504")
def holds_answer_cursor(content: dict) -> bool:
    """Whether an encoded tool answer may be replayed to a polling client.

    False when it hands out a cursor whose snapshot is gone: a client given
    that cursor again would be refused on every following read.
    """
    # delta_poll puts the cursor first; the whole tree is not decoded again.
    found = re.match(r'\{"poll_cursor": "([0-9a-f]+)"', content["content"][0]["text"])
    if not found:
        return True
    with _lock:
        return any(token == found[1] for _, token in _snapshots)


@implements("REQ-393")
def declare_poll_arguments(schemas: list[dict]) -> None:
    """Expose the poll protocol through MCP tool discovery."""
    for schema in schemas:
        if schema["name"] not in {
            "pipeline_status",
            "projection_get",
            "tree",
            "list_all_elements",
        }:
            continue
        schema["inputSchema"]["properties"].update(
            {
                "poll": {
                    "type": "boolean",
                    "description": "Remember this read for delta polling.",
                },
                "poll_cursor": {
                    "type": "string",
                    "description": "Cursor from the previous poll. Unchanged answers are {}.",
                },
            }
        )
