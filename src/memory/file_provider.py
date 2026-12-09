"""FileMemoryProvider — customer (shared) and personal (per-agent) memory,
backed by flat Markdown-ish files under ``<project>/memory/``.

Layout::

    <project>/memory/CUSTOMER.md              — shared, size-limited
    <project>/memory/agents/<agent_key>/MEMORY.md  — per-agent, size-limited

Entries are separated by a line containing only ``§`` so a single entry
may itself span multiple lines. The character limit *is* the curation
mechanism: writers must trim or replace existing entries to make room
for new ones rather than appending forever.

Snapshots are loaded once in :meth:`initialize` and never refreshed
mid-session: the whole point of freezing them is to keep the assembled
system-prompt prefix byte-for-byte stable across an agent's session, so
LLM providers' prompt caching stays effective. Writes still land on disk
immediately (atomically) — they simply take effect starting the next
session/process, not the current one.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from src.agents.registry import MemoryPolicy
from src.config import get_logger
from src.memory.base import MemoryProvider
from src.providers.base import ToolDef, make_tool_params
from src.tracing import emit_op_event, implements

logger = get_logger(__name__)

_DELIM = "§"

# Delegation ledger: a single "§"-delimited personal-memory entry, keyed by
# its "## Delegations" heading, that on_delegation() appends one outcome
# line to on every call. Bounded independently of personal_limit (its own
# 800-char/20-line caps), but its bytes still count toward personal_limit
# like any other entry -- a very small personal_limit can still reject the
# ledger write same as it would any other entry.
_LEDGER_HEADING = "## Delegations"
_LEDGER_MAX_LINES = 20
_LEDGER_MAX_CHARS = 800


def _parse_entries(text: str) -> list[str]:
    """Split file text into entries on lines that are exactly ``§``."""
    if not text.strip():
        return []
    entries: list[str] = []
    current: list[str] = []
    for line in text.split("\n"):
        if line.strip() == _DELIM:
            entry = "\n".join(current).strip("\n")
            if entry.strip():
                entries.append(entry)
            current = []
        else:
            current.append(line)
    tail = "\n".join(current).strip("\n")
    if tail.strip():
        entries.append(tail)
    return entries


def _serialize_entries(entries: list[str]) -> str:
    return f"\n{_DELIM}\n".join(entry.strip("\n") for entry in entries)


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f"{path.name}.tmp{os.getpid()}")
    tmp_path.write_text(text, encoding="utf-8")
    os.replace(tmp_path, path)


def _hash16(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


class FileMemoryProvider(MemoryProvider):
    """Customer (shared) + personal (per-agent) memory, flat-file backed."""

    def __init__(
        self,
        project_path: str | Path,
        *,
        customer_limit: int = 1500,
        personal_limit: int = 2200,
        policy_for: Callable[[str], MemoryPolicy],
    ) -> None:
        self._project_path = Path(project_path)
        self._memory_dir = self._project_path / "memory"
        self._customer_path = self._memory_dir / "CUSTOMER.md"
        self._personal_dir = self._memory_dir / "agents"
        self._customer_limit = customer_limit
        self._personal_limit = personal_limit
        self._policy_for = policy_for

        # Frozen-at-session-start snapshots (see module docstring).
        self._customer_snapshot: str | None = None
        self._personal_snapshot: dict[str, str] = {}

    @property
    def name(self) -> str:
        return "file"

    def _personal_path(self, agent_key: str) -> Path:
        return self._personal_dir / agent_key / "MEMORY.md"

    @staticmethod
    def _read(path: Path) -> str:
        try:
            return path.read_text(encoding="utf-8")
        except OSError:
            return ""

    # ── Snapshot lifecycle ───────────────────────────────────────────

    def initialize(self, agent_key: str) -> None:
        if self._customer_snapshot is None:
            self._customer_snapshot = self._read(self._customer_path)
        if agent_key not in self._personal_snapshot:
            personal_path = self._personal_path(agent_key)
            self._personal_snapshot[agent_key] = self._read(personal_path)

    # ── Prompt blocks (served from the frozen snapshot) ─────────────

    def customer_block(self, agent_key: str) -> str:
        policy = self._policy_for(agent_key)
        if policy.customer == "none":
            return ""
        if self._customer_snapshot is None:
            self.initialize(agent_key)
        text = (self._customer_snapshot or "").strip()
        return f"## Customer / Product Memory\n\n{text}" if text else ""

    def system_prompt_block(self, agent_key: str) -> str:
        policy = self._policy_for(agent_key)
        if not policy.personal:
            return ""
        if agent_key not in self._personal_snapshot:
            self.initialize(agent_key)
        text = (self._personal_snapshot.get(agent_key) or "").strip()
        return f"## Personal Memory\n\n{text}" if text else ""

    # ── Tool ───────────────────────────────────────────────────────

    def tool_schemas(self) -> list[ToolDef]:
        return [
            ToolDef(
                name="memory",
                description=(
                    "Manage your persistent memory. target=customer is the "
                    "shared customer/product memory (subject to your write "
                    "policy); target=personal is your own long-term memory. "
                    "Entries are size-limited — curate, don't dump. 'old' is "
                    "a unique substring identifying an existing entry, "
                    "required for replace/remove."
                ),
                parameters=make_tool_params(
                    {
                        "action": {
                            "type": "string",
                            "enum": ["add", "replace", "remove"],
                        },
                        "target": {
                            "type": "string",
                            "enum": ["customer", "personal"],
                        },
                        "content": {
                            "type": "string",
                            "description": "New entry text (required for add/replace)",
                        },
                        "old": {
                            "type": "string",
                            "description": (
                                "Unique substring of the entry to replace/remove"
                            ),
                        },
                    },
                    required=["action", "target"],
                ),
            )
        ]

    @implements("MOD-013")
    def handle_tool_call(self, name: str, args: dict, agent_key: str) -> str:
        """"""
        if name != "memory":
            return json.dumps({"error": f"Unknown memory tool: {name}"})

        action = args.get("action")
        target = args.get("target")
        content = (args.get("content") or "").strip()
        old = args.get("old")

        if target not in ("customer", "personal"):
            return json.dumps({"error": "target must be 'customer' or 'personal'"})
        if action not in ("add", "replace", "remove"):
            return json.dumps({"error": "action must be 'add', 'replace' or 'remove'"})

        policy = self._policy_for(agent_key)
        if target == "customer":
            if policy.customer == "none":
                return json.dumps(
                    {"error": "This agent has no access to customer memory."}
                )
            if policy.customer == "read":
                return json.dumps(
                    {"error": "This agent has read-only access to customer memory."}
                )
            path = self._customer_path
            limit = self._customer_limit
        else:
            if not policy.personal:
                return json.dumps({"error": "This agent has no personal memory."})
            path = self._personal_path(agent_key)
            limit = self._personal_limit

        entries = _parse_entries(self._read(path))
        chars_before = len(_serialize_entries(entries))

        if action == "add":
            if not content:
                return json.dumps({"error": "content is required for 'add'"})
            new_entries = entries + [content]
            entry_for_hash = content
        else:
            if not old:
                return json.dumps({"error": f"'old' is required for '{action}'"})
            matches = [i for i, e in enumerate(entries) if old in e]
            if not matches:
                return json.dumps({"error": f"No entry contains {old!r}"})
            if len(matches) > 1:
                return json.dumps(
                    {
                        "error": (
                            f"{len(matches)} entries contain {old!r} — use a "
                            "longer, unique substring"
                        )
                    }
                )
            idx = matches[0]
            new_entries = list(entries)
            if action == "replace":
                if not content:
                    return json.dumps({"error": "content is required for 'replace'"})
                new_entries[idx] = content
                entry_for_hash = content
            else:  # remove
                entry_for_hash = new_entries.pop(idx)

        new_text = _serialize_entries(new_entries)
        chars_after = len(new_text)
        if chars_after > limit:
            return json.dumps(
                {
                    "error": (
                        f"{target} memory would be {chars_after}/{limit} chars — "
                        "curate: shorten or remove an existing entry first."
                    )
                }
            )

        _atomic_write(path, new_text)

        emit_op_event(
            "memory/write",
            "info",
            "memory/write",
            {
                "target": target,
                "action": action,
                "chars_before": chars_before,
                "chars_after": chars_after,
                "entry_hash": _hash16(entry_for_hash),
            },
            project_path=self._project_path,
            agent=agent_key,
            element_id="MOD-013",
            delivery=True,
            operation="memory/write",
            outcome="ok",
        )

        return json.dumps(
            {"ok": True, "target": target, "action": action, "chars": chars_after}
        )

    # ── Delegation ledger ─────────────────────────────────────────────

    @implements("MOD-013")
    def on_delegation(
        self,
        task: str,
        result: str,
        agent_key: str,
        child_agent: str,
        status: str = "ok",
    ) -> None:
        """Append one outcome line to the personal delegation ledger.

        The ledger is a single entry (own ``§``-delimited block) in the
        agent's personal MEMORY.md, headed by ``"## Delegations"``, holding
        one ``YYYY-MM-DD child=<key> status=<status> task="<60 chars>"``
        line per delegation outcome — most recent last. Bounded to the last
        20 lines and 800 chars (oldest dropped first); best-effort, never
        raises (mirrors every other lifecycle hook in this class).

        """
        path = self._personal_path(agent_key)
        entries = _parse_entries(self._read(path))
        chars_before = len(_serialize_entries(entries))

        ledger_idx = next(
            (i for i, e in enumerate(entries) if e.startswith(_LEDGER_HEADING)), None
        )
        lines: list[str] = []
        if ledger_idx is not None:
            body = entries[ledger_idx][len(_LEDGER_HEADING) :].strip("\n")
            lines = [ln for ln in body.split("\n") if ln.strip()]

        today = datetime.now(UTC).strftime("%Y-%m-%d")
        task_excerpt = " ".join((task or "").split())[:60]
        lines.append(
            f'{today} child={child_agent} status={status} task="{task_excerpt}"'
        )
        lines = lines[-_LEDGER_MAX_LINES:]

        ledger_entry = _LEDGER_HEADING + "\n" + "\n".join(lines)
        while len(ledger_entry) > _LEDGER_MAX_CHARS and len(lines) > 1:
            lines = lines[1:]
            ledger_entry = _LEDGER_HEADING + "\n" + "\n".join(lines)

        if ledger_idx is not None:
            entries[ledger_idx] = ledger_entry
        else:
            entries.append(ledger_entry)

        new_text = _serialize_entries(entries)
        chars_after = len(new_text)
        _atomic_write(path, new_text)

        emit_op_event(
            "memory/write",
            "info",
            "memory/write",
            {
                "target": "personal",
                "action": "ledger",
                "chars_before": chars_before,
                "chars_after": chars_after,
                "entry_hash": _hash16(ledger_entry),
            },
            project_path=self._project_path,
            agent=agent_key,
            element_id="MOD-013",
            delivery=True,
            operation="memory/write",
            outcome="ok",
        )
