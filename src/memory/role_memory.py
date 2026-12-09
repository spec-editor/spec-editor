"""Role MEMORY store — curated environment-fact / run-lesson statements per role.



This module covers the record model, persistence and the read/list/snapshot
API for a role's curated MEMORY notes, the configurable per-role character
limit and short-statement format validator, rejection of self-instruction
statements, over-limit consolidation (merging/shortening semantically close
entries instead of dropping the newest entry), and the owner write_approval
queue: every entry an agent writes lands ``pending`` (see :meth:`add`) and is
excluded from :meth:`snapshot` — the text glued into the role's prompt — until
an owner calls :meth:`approve` or :meth:`reject`. Every approve/reject/rollback
is appended to a per-role audit log (:meth:`audit_log`) with the entry's
before/after state, and :meth:`rollback` reverts an applied change back to the
state recorded by an earlier audit entry.

:class:`RoleMemoryProvider` is the :class:`~src.memory.base.MemoryProvider`
that plugs a role's curated MEMORY into the run's normal prompt-assembly
pipeline (:class:`src.memory.manager.MemoryManager`, wired up for a run by
:func:`src.memory.create_memory_manager`): at run start ``initialize`` takes
the frozen :meth:`RoleMemoryStore.snapshot` for the agent's role and
``system_prompt_block`` glues its text into the prompt's *personal* layer for
the rest of the run, matching how every other provider freezes its snapshot
once per session. Episodic search over the run journal and transcripts (both
are journaled events — see ``run/transcript`` in
:mod:`src.journal.models`) is delegated to
:class:`~src.memory.episodic.EpisodicProvider`: its ``prefetch`` feeds the
prompt's *episodic* layer every turn, and :meth:`RoleMemoryProvider.search`
exposes the same index as an explicit query API a role (or a tool built on
top of it) can call.

Layout::

    <project>/memory/roles/<role>.json       — list of RoleMemoryEntry, newest last
    <project>/memory/roles/<role>.audit.jsonl — append-only AuditLogEntry log
"""

from __future__ import annotations

import builtins
import json
import os
import re
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from enum import Enum
from pathlib import Path

import yaml
from pydantic import BaseModel, Field

from src.memory.base import MemoryProvider
from src.memory.episodic import EpisodicProvider
from src.memory.episodic_policy import EpisodicPolicy
from src.providers.base import ToolDef, make_tool_params
from src.tracing import implements, implements_module

implements_module("COM-053")


DEFAULT_CHAR_LIMIT = 2000

# A "brief statement": one line, no leading/trailing whitespace, no wrapping
# quotes, and short enough to stay skimmable in a system prompt.
_MAX_STATEMENT_CHARS = 240


class MemorySource(str, Enum):
    """Where a role-memory statement came from."""

    ENV_FACT = "env_fact"
    RUN_LESSON = "run_lesson"


class MemoryStatus(str, Enum):
    """Lifecycle status of a role-memory entry."""

    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


class StatementFormatError(ValueError):
    """Raised when a statement does not look like a brief factual statement."""


class SelfInstructionError(ValueError):
    """Raised when a statement reads as an imperative self-directive.

    MEMORY holds curated facts/lessons ("CI runs on Python 3.12"), not
    instructions the role writes to command its future self ("remember to
    always run tests first"). The latter is rejected at write time.
    """

    def __init__(self, statement: str, trigger: str) -> None:
        self.statement = statement
        self.trigger = trigger
        super().__init__(
            f"statement reads as a self-instruction (matches {trigger!r}) — "
            "MEMORY holds facts/lessons, not self-directives; rephrase as a "
            "statement of fact"
        )


# Phrases that mark a statement as an imperative command the role is
# giving its future self, rather than a fact/lesson stated about the world
# (e.g. "prefer small diffs" is a lesson; "remember to prefer small diffs
# next time" is a self-instruction).
_SELF_INSTRUCTION_PATTERNS = [
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"\bremember to\b",
        r"\bnote to self\b",
        r"\b(don'?t|do not) forget to\b",
        r"\bmake sure (to|you)\b",
        r"\bbe sure to\b",
        r"^next time,?\s",
        r"^always (remember|check|verify|make sure)\b",
        r"\bnever forget\b",
        r"^you (must|should|need to)\b",
        r"^i (must|should|need to) (remember|always|never)\b",
    )
]


def reject_self_instruction(text: str) -> None:
    """Raise :class:`SelfInstructionError` if ``text`` is a self-directive."""
    for pattern in _SELF_INSTRUCTION_PATTERNS:
        if pattern.search(text):
            raise SelfInstructionError(text, pattern.pattern)


class MemoryLimitExceededError(ValueError):
    """Raised when adding an entry would exceed a role's character limit."""

    def __init__(self, role: str, chars_used: int, added: int, limit: int) -> None:
        self.role = role
        self.chars_used = chars_used
        self.added = added
        self.limit = limit
        super().__init__(
            f"role {role!r} memory would be {chars_used + added}/{limit} chars — "
            "consolidate (merge/shorten) existing entries first"
        )


def validate_statement(text: str) -> str:
    """Validate ``text`` as a brief MEMORY statement; return it normalized.

    A valid statement is non-empty, a single line (no embedded newlines),
    and no longer than :data:`_MAX_STATEMENT_CHARS` once collapsed to
    single spaces. Raises :class:`StatementFormatError` otherwise.
    """
    if "\n" in (text or ""):
        raise StatementFormatError("statement must be a single line")
    normalized = " ".join((text or "").split())
    if not normalized:
        raise StatementFormatError("statement must not be empty")
    if len(normalized) > _MAX_STATEMENT_CHARS:
        raise StatementFormatError(
            f"statement is {len(normalized)} chars, exceeds the "
            f"{_MAX_STATEMENT_CHARS}-char limit for a brief statement"
        )
    if re.match(r"^['\"].*['\"]$", normalized):
        raise StatementFormatError("statement must not be wrapped in quotes")
    return normalized


class RoleMemoryEntry(BaseModel):
    """One curated MEMORY note for a role."""

    id: str
    role: str
    statement: str
    source: MemorySource
    status: MemoryStatus = MemoryStatus.PENDING
    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC))


class RoleMemorySnapshot(BaseModel):
    """The approved MEMORY state for a role at a point in time."""

    role: str
    entries: list[RoleMemoryEntry]
    chars_used: int
    char_limit: int
    generated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))

    def as_text(self) -> str:
        """Render as the block glued into the role's prompt at run start."""
        if not self.entries:
            return ""
        lines = [f"- ({e.source.value}) {e.statement}" for e in self.entries]
        return "\n".join(lines)


class AuditAction(str, Enum):
    """What an audit log record documents."""

    APPROVE = "approve"
    REJECT = "reject"
    ROLLBACK = "rollback"


class MemoryAuditError(ValueError):
    """Raised for an invalid approve/reject/rollback request."""


class AuditLogEntry(BaseModel):
    """One append-only record of an applied change to a role's MEMORY.

    ``before``/``after`` are the full entry state on each side of the
    change, so the record doubles as its own diff; :meth:`rollback` restores
    ``before`` verbatim.
    """

    id: str
    role: str
    entry_id: str
    action: AuditAction
    actor: str | None = None
    reason: str | None = None
    before: RoleMemoryEntry | None
    after: RoleMemoryEntry | None
    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC))


# Two statements merge only when at least this fraction of their words
# overlap — high enough that unrelated notes are never folded together.
_SIMILARITY_THRESHOLD = 0.5


def _words(statement: str) -> set[str]:
    return {w.lower() for w in statement.split()}


def _similarity(a: str, b: str) -> float:
    """Word-overlap (Jaccard) closeness between two statements, 0..1."""
    words_a, words_b = _words(a), _words(b)
    if not words_a or not words_b:
        return 0.0
    return len(words_a & words_b) / len(words_a | words_b)


def _merge_statements(a: str, b: str) -> str | None:
    """Combine two close statements into one short statement, or ``None``.

    Keeps every fact from both: ``a`` verbatim plus whatever words in ``b``
    are not already covered by ``a``. Returns ``None`` if the merge would
    not fit the per-statement length limit (callers should then leave the
    pair unmerged rather than silently drop content).
    """
    seen = _words(a)
    extra = [w for w in b.split() if w.lower() not in seen]
    merged = a if not extra else f"{a}; {' '.join(extra)}"
    if len(merged) > _MAX_STATEMENT_CHARS:
        return None
    return merged


def _consolidate(
    entries: list[RoleMemoryEntry], *, needed: int, limit: int
) -> list[RoleMemoryEntry] | None:
    """Merge/shorten close entries until ``needed`` extra chars fit under
    ``limit``, without dropping any entry outright.

    Repeatedly merges the closest matching pair of same-role/status/source
    entries (highest word-overlap first) until there is room, or returns
    ``None`` once no further merge is possible. Every merge preserves both
    original statements' distinct words (see :func:`_merge_statements`), so
    no fact is discarded — only the ever-more-similar wording is folded
    together.
    """
    entries = list(entries)
    while sum(len(e.statement) for e in entries) + needed > limit:
        best_pair: tuple[int, int] | None = None
        best_score = 0.0
        for i in range(len(entries)):
            for j in range(i + 1, len(entries)):
                if entries[i].status != entries[j].status:
                    continue
                if entries[i].source != entries[j].source:
                    continue
                score = _similarity(entries[i].statement, entries[j].statement)
                if score > best_score:
                    best_score, best_pair = score, (i, j)
        if best_pair is None or best_score < _SIMILARITY_THRESHOLD:
            return None
        i, j = best_pair
        merged_text = _merge_statements(entries[i].statement, entries[j].statement)
        if merged_text is None:
            return None
        merged_entry = RoleMemoryEntry(
            id=uuid.uuid4().hex[:12],
            role=entries[i].role,
            statement=merged_text,
            source=entries[i].source,
            status=entries[i].status,
            timestamp=max(entries[i].timestamp, entries[j].timestamp),
        )
        entries = [e for k, e in enumerate(entries) if k not in (i, j)]
        entries.insert(i, merged_entry)
    return entries


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f"{path.name}.tmp{os.getpid()}")
    tmp_path.write_text(text, encoding="utf-8")
    os.replace(tmp_path, path)


class RoleMemoryStore:
    """Persists and serves curated MEMORY entries, one file per role."""

    def __init__(
        self,
        project_path: str | Path,
        *,
        char_limit: int | Callable[[str], int] = DEFAULT_CHAR_LIMIT,
    ) -> None:
        self._project_path = Path(project_path)
        self._dir = self._project_path / "memory" / "roles"
        self._char_limit = char_limit

    def char_limit_for(self, role: str) -> int:
        if callable(self._char_limit):
            return int(self._char_limit(role))
        return int(self._char_limit)

    def _path(self, role: str) -> Path:
        return self._dir / f"{role}.json"

    def _load(self, role: str) -> list[RoleMemoryEntry]:
        try:
            raw = self._path(role).read_text(encoding="utf-8")
        except OSError:
            return []
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return []
        return [RoleMemoryEntry.model_validate(item) for item in data]

    @implements("COM-2206")
    def _save(self, role: str, entries: list[RoleMemoryEntry]) -> None:
        """Persist an actual role memory write."""
        payload = json.dumps(
            [entry.model_dump(mode="json") for entry in entries],
            ensure_ascii=False,
            indent=2,
        )
        _atomic_write(self._path(role), payload)
        from src.roles.self_improvement import _emit

        _emit(self._project_path, "memory/write", role, {"entries": len(entries)})

    # ── Writes ───────────────────────────────────────────────────────

    def add(
        self,
        role: str,
        statement: str,
        source: MemorySource | str,
        *,
        status: MemoryStatus | str = MemoryStatus.PENDING,
    ) -> RoleMemoryEntry:
        """Validate, size-check and persist a new entry for ``role``."""
        normalized = validate_statement(statement)
        reject_self_instruction(normalized)
        entries = self._load(role)
        chars_used = sum(len(e.statement) for e in entries)
        limit = self.char_limit_for(role)
        if chars_used + len(normalized) > limit:
            consolidated = _consolidate(entries, needed=len(normalized), limit=limit)
            if consolidated is None:
                raise MemoryLimitExceededError(
                    role=role,
                    chars_used=chars_used,
                    added=len(normalized),
                    limit=limit,
                )
            entries = consolidated
        entry = RoleMemoryEntry(
            id=uuid.uuid4().hex[:12],
            role=role,
            statement=normalized,
            source=MemorySource(source),
            status=MemoryStatus(status),
        )
        entries.append(entry)
        self._save(role, entries)
        return entry

    # ── Reads ────────────────────────────────────────────────────────

    def read(self, role: str, entry_id: str) -> RoleMemoryEntry | None:
        """Fetch one entry for ``role`` by id, or ``None`` if not found."""
        for entry in self._load(role):
            if entry.id == entry_id:
                return entry
        return None

    def list(
        self,
        role: str,
        *,
        status: MemoryStatus | str | None = None,
        source: MemorySource | str | None = None,
    ) -> list[RoleMemoryEntry]:
        """List entries for ``role``, oldest first, optionally filtered."""
        entries = self._load(role)
        if status is not None:
            wanted_status = MemoryStatus(status)
            entries = [e for e in entries if e.status == wanted_status]
        if source is not None:
            wanted_source = MemorySource(source)
            entries = [e for e in entries if e.source == wanted_source]
        return entries

    def snapshot(self, role: str) -> RoleMemorySnapshot:
        """Approved-only snapshot to glue into the role's prompt at run start."""
        approved = [e for e in self._load(role) if e.status == MemoryStatus.APPROVED]
        chars_used = sum(len(e.statement) for e in approved)
        return RoleMemorySnapshot(
            role=role,
            entries=approved,
            chars_used=chars_used,
            char_limit=self.char_limit_for(role),
        )

    # ── write_approval queue (owner approve/reject/rollback) ───────────

    def _audit_path(self, role: str) -> Path:
        return self._dir / f"{role}.audit.jsonl"

    def _append_audit(self, entry: AuditLogEntry) -> None:
        path = self._audit_path(entry.role)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(entry.model_dump_json())
            handle.write("\n")

    def audit_log(
        self, role: str, *, entry_id: str | None = None
    ) -> builtins.list[AuditLogEntry]:
        """The append-only history of approve/reject/rollback for ``role``."""
        try:
            raw = self._audit_path(role).read_text(encoding="utf-8")
        except OSError:
            return []
        records = [
            AuditLogEntry.model_validate_json(line)
            for line in raw.splitlines()
            if line.strip()
        ]
        if entry_id is not None:
            records = [r for r in records if r.entry_id == entry_id]
        return records

    def _pending_entry(
        self, role: str, entry_id: str
    ) -> tuple[builtins.list[RoleMemoryEntry], int]:
        entries = self._load(role)
        for index, entry in enumerate(entries):
            if entry.id == entry_id:
                if entry.status != MemoryStatus.PENDING:
                    raise MemoryAuditError(
                        f"entry {entry_id!r} for role {role!r} is "
                        f"{entry.status.value}, not pending"
                    )
                return entries, index
        raise MemoryAuditError(f"no pending entry {entry_id!r} for role {role!r}")

    def approve(
        self, role: str, entry_id: str, *, actor: str | None = None
    ) -> RoleMemoryEntry:
        """Owner approval: a pending entry is applied and enters :meth:`snapshot`."""
        entries, index = self._pending_entry(role, entry_id)
        before = entries[index]
        after = before.model_copy(update={"status": MemoryStatus.APPROVED})
        entries[index] = after
        self._save(role, entries)
        self._append_audit(
            AuditLogEntry(
                id=uuid.uuid4().hex[:12],
                role=role,
                entry_id=entry_id,
                action=AuditAction.APPROVE,
                actor=actor,
                before=before,
                after=after,
            )
        )
        return after

    def reject(
        self,
        role: str,
        entry_id: str,
        *,
        actor: str | None = None,
        reason: str | None = None,
    ) -> RoleMemoryEntry:
        """Owner rejection: a pending entry is dropped, never reaching the snapshot."""
        entries, index = self._pending_entry(role, entry_id)
        before = entries[index]
        after = before.model_copy(update={"status": MemoryStatus.REJECTED})
        entries[index] = after
        self._save(role, entries)
        self._append_audit(
            AuditLogEntry(
                id=uuid.uuid4().hex[:12],
                role=role,
                entry_id=entry_id,
                action=AuditAction.REJECT,
                actor=actor,
                reason=reason,
                before=before,
                after=after,
            )
        )
        return after

    def rollback(
        self, role: str, audit_id: str, *, actor: str | None = None
    ) -> RoleMemoryEntry:
        """Revert the change recorded by audit record ``audit_id`` to its prior state.

        Restores the entry to the ``before`` state captured on that audit
        record (e.g. rolling back an approve puts the entry back to
        ``pending``) and appends a new ``rollback`` record — the audit log
        itself is never rewritten, only extended.
        """
        record = next((r for r in self.audit_log(role) if r.id == audit_id), None)
        if record is None:
            raise MemoryAuditError(f"no audit record {audit_id!r} for role {role!r}")
        if record.before is None:
            raise MemoryAuditError(
                f"audit record {audit_id!r} has no prior state to restore"
            )

        entries = self._load(role)
        index = next(
            (i for i, e in enumerate(entries) if e.id == record.entry_id), None
        )
        if index is None:
            raise MemoryAuditError(
                f"entry {record.entry_id!r} no longer exists for role {role!r}"
            )

        current = entries[index]
        restored = record.before
        entries[index] = restored
        self._save(role, entries)
        self._append_audit(
            AuditLogEntry(
                id=uuid.uuid4().hex[:12],
                role=role,
                entry_id=record.entry_id,
                action=AuditAction.ROLLBACK,
                actor=actor,
                reason=f"rollback of audit record {record.id}",
                before=current,
                after=restored,
            )
        )
        return restored


def _load_role_memory_config(project_path: str | Path) -> dict:
    path = Path(project_path) / "local.yaml"
    if not path.exists():
        return {}
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except Exception:
        return {}
    memory_config = data.get("memory") if isinstance(data, dict) else None
    return memory_config if isinstance(memory_config, dict) else {}


def create_role_memory_store(project_path: str | Path) -> RoleMemoryStore:
    """Build a :class:`RoleMemoryStore` from ``local.yaml``'s ``memory:`` block.

    ``memory.role_memory_limit`` sets the default per-role char limit
    (:data:`DEFAULT_CHAR_LIMIT` if unset); ``memory.role_memory_limits``
    (a ``{role: limit}`` mapping) overrides it for specific roles.
    """
    config = _load_role_memory_config(project_path)
    default_limit = int(config.get("role_memory_limit", DEFAULT_CHAR_LIMIT))
    overrides = config.get("role_memory_limits")
    overrides = overrides if isinstance(overrides, dict) else {}

    def char_limit(role: str) -> int:
        return int(overrides.get(role, default_limit))

    return RoleMemoryStore(project_path, char_limit=char_limit)


@implements("COM-053")
class RoleMemoryProvider(MemoryProvider):
    """Glues a role's curated MEMORY snapshot and episodic search into a run.



    ``role_for`` resolves the ``agent_key`` a run's :class:`MemoryManager` is
    built for (e.g. ``"coder-1"``, one running instance) to the role name
    :class:`RoleMemoryStore` curates notes under (e.g. ``"coding"``, shared by
    every instance of that role) — defaults to the identity mapping, so a
    caller that already keys agents by role name needs no override.
    """

    def __init__(
        self,
        project_path: str | Path,
        *,
        role_for: Callable[[str], str] | None = None,
        store: RoleMemoryStore | None = None,
        episodic: EpisodicProvider | None = None,
    ) -> None:
        self._project_path = Path(project_path)
        self._role_for = role_for or (lambda agent_key: agent_key)
        self._store = store or create_role_memory_store(project_path)
        # While episodic memory is off no provider is built, so no index is
        # touched and no connection is opened.
        if episodic is None and EpisodicPolicy.load(self._project_path).enabled:
            episodic = EpisodicProvider(project_path)
        self._episodic = episodic
        self._snapshots: dict[str, str] = {}

    @property
    def name(self) -> str:
        return "role_memory"

    def initialize(self, agent_key: str) -> None:
        """Freeze this run's MEMORY snapshot without starting an indexing pass."""
        role = self._role_for(agent_key)
        self._snapshots[agent_key] = self._store.snapshot(role).as_text()
        if self._episodic is not None:
            self._episodic.initialize(agent_key)

    def system_prompt_block(self, agent_key: str) -> str:
        """The run-start MEMORY snapshot frozen by :meth:`initialize`."""
        return self._snapshots.get(agent_key, "")

    def prefetch(self, query: str, agent_key: str) -> str:
        """Episodic recall for the upcoming turn, over the run journal/transcripts."""
        if self._episodic is None:
            return ""
        return self._episodic.prefetch(query, agent_key)

    def search(self, query: str, k: int = 5) -> list[dict]:
        """Explicit episodic search API over the run journal and transcripts."""
        if self._episodic is None:
            return []
        self._episodic.index_new()
        return self._episodic.search(query, k=k)

    # ── Tool: let the running agent propose a MEMORY lesson ────────────

    def tool_schemas(self) -> list[ToolDef]:
        return [
            ToolDef(
                name="propose_memory_lesson",
                description=(
                    "Propose a curated MEMORY statement (env fact or run "
                    "lesson) for your role. Lands pending in the owner's "
                    "write_approval queue and only affects future runs' "
                    "prompts once an owner approves it — never this run."
                ),
                parameters=make_tool_params(
                    {
                        "statement": {
                            "type": "string",
                            "description": (
                                "One brief factual statement, single line, "
                                "not phrased as a self-instruction."
                            ),
                        },
                        "source": {
                            "type": "string",
                            "enum": [s.value for s in MemorySource],
                        },
                    },
                    required=["statement", "source"],
                ),
            )
        ]

    def handle_tool_call(self, name: str, args: dict, agent_key: str) -> str:
        if name != "propose_memory_lesson":
            return json.dumps({"error": f"Unknown role_memory tool: {name}"})
        role = self._role_for(agent_key)
        try:
            entry = self._store.add(
                role, args.get("statement", ""), args.get("source", "")
            )
        except (
            StatementFormatError,
            SelfInstructionError,
            MemoryLimitExceededError,
        ) as exc:
            return json.dumps({"error": str(exc)})
        return json.dumps(
            {
                "ok": True,
                "id": entry.id,
                "status": entry.status.value,
                "note": "pending owner write_approval; excluded from prompts until approved",
            }
        )
