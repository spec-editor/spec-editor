"""Duty-coordinator outcome memory and learned-rule candidates.




Extends the role memory (COM-053): each labeled outcome of the duty
coordinator (SRC-1331) writes one entry. A confirmed outcome is positive
(pattern, action, effect); an overridden, reverted or missed outcome is
negative (pattern, wrong or missing action, what a person did instead).

:meth:`DutyMemoryStore.select_for_prompt` picks the entries most similar to a
new fault or question, split between positive and negative, within the token
bound of the duty prompt. :meth:`DutyMemoryStore.propose_rule_candidates`
turns a pattern present in at least three entries of one polarity into a
learned-rule candidate; a candidate only enters the duty SOUL when a human
accepts it (:meth:`accept_candidate`), and every acceptance is recorded as a
role configuration change (COM-2075). The SOUL itself is created by a human
(:meth:`create_soul`), never automatically (COM-2074).

Layout::

    <project>/memory/duty/entries.json     — list of DutyMemoryEntry
    <project>/memory/duty/candidates.json  — list of RuleCandidate
    <project>/memory/duty/config_changes.jsonl — accepted-rule change log
    <project>/memory/duty/SOUL.md          — human-created SOUL
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel, Field

from src.memory.role_memory import _atomic_write, _similarity
from src.tracing import implements_module

implements_module("COM-2200", "COM-2201")


RULE_CANDIDATE_THRESHOLD = 3
DEFAULT_TOKEN_BOUND = 400
MIN_SIMILARITY = 0.2

POSITIVE_OUTCOMES = frozenset({"confirmed"})
NEGATIVE_OUTCOMES = frozenset({"overridden", "reverted", "missed"})


class DutyMemoryEntry(BaseModel):
    id: str
    polarity: str  # "positive" | "negative"
    outcome: str
    pattern: str
    action: str  # positive: action taken; negative: wrong or missing action
    result: str  # positive: effect; negative: what a person did instead
    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC))


class RuleCandidate(BaseModel):
    id: str
    pattern: str
    polarity: str
    entry_ids: list[str]
    status: str = "proposed"  # proposed | accepted


def estimate_tokens(text: str) -> int:
    return max(1, len(text) // 4) if text else 0


def render_entry(entry: DutyMemoryEntry) -> str:
    if entry.polarity == "positive":
        return f"+ {entry.pattern} -> {entry.action} => {entry.result}"
    return f"- {entry.pattern} -> {entry.action} (person did: {entry.result})"


class DutyMemoryStore:
    def __init__(self, project_path: str | Path) -> None:
        self._dir = Path(project_path) / "memory" / "duty"

    def _read(self, name: str) -> list[dict]:
        try:
            return json.loads((self._dir / name).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return []

    def _write(self, name: str, items: list[BaseModel]) -> None:
        payload = json.dumps(
            [i.model_dump(mode="json") for i in items], ensure_ascii=False, indent=2
        )
        _atomic_write(self._dir / name, payload)

    def entries(self) -> list[DutyMemoryEntry]:
        return [DutyMemoryEntry.model_validate(i) for i in self._read("entries.json")]

    def candidates(self) -> list[RuleCandidate]:
        return [RuleCandidate.model_validate(i) for i in self._read("candidates.json")]

    # ── COM-2200 ─────────────────────────────────────────────────────

    def record_duty_outcome_memory(
        self, outcome: str, pattern: str, action: str, result: str
    ) -> DutyMemoryEntry:
        """Write one entry for a labeled outcome (confirmed => positive)."""
        if outcome in POSITIVE_OUTCOMES:
            polarity = "positive"
        elif outcome in NEGATIVE_OUTCOMES:
            polarity = "negative"
        else:
            raise ValueError(f"unknown duty outcome label: {outcome!r}")
        entry = DutyMemoryEntry(
            id=uuid.uuid4().hex[:12],
            polarity=polarity,
            outcome=outcome,
            pattern=pattern.strip(),
            action=action.strip(),
            result=result.strip(),
        )
        self._write("entries.json", [*self.entries(), entry])
        return entry

    def select_duty_memory_for_prompt(
        self, query: str, token_bound: int = DEFAULT_TOKEN_BOUND
    ) -> str:
        """Most similar positive and negative entries within ``token_bound``."""
        ranked = sorted(
            self.entries(), key=lambda e: _similarity(query, e.pattern), reverse=True
        )
        by_polarity = {
            p: [
                e
                for e in ranked
                if e.polarity == p and _similarity(query, e.pattern) >= MIN_SIMILARITY
            ]
            for p in ("positive", "negative")
        }
        lines: list[str] = []
        used = 0
        # Alternate so both polarities are represented when the bound is tight.
        for i in range(max(map(len, by_polarity.values()), default=0)):
            for p in ("positive", "negative"):
                if i >= len(by_polarity[p]):
                    continue
                line = render_entry(by_polarity[p][i])
                cost = estimate_tokens(line)
                if used + cost > token_bound:
                    continue
                lines.append(line)
                used += cost
        return "\n".join(lines)

    # ── COM-2201 ─────────────────────────────────────────────────────

    def create_soul(self, text: str, *, by_human: bool) -> Path:
        """Create the duty SOUL; refuses anything but an explicit human act."""
        if not by_human:
            raise PermissionError(
                "the duty SOUL is created by a human, never automatically"
            )
        path = self._dir / "SOUL.md"
        _atomic_write(path, text)
        return path

    def propose_duty_rule_candidate(self) -> list[RuleCandidate]:
        """Propose a candidate per pattern seen in >= 3 entries of a polarity."""
        groups: dict[tuple[str, str], list[str]] = {}
        for e in self.entries():
            groups.setdefault((e.polarity, e.pattern.lower()), []).append(e.id)
        existing = {(c.polarity, c.pattern.lower()) for c in self.candidates()}
        new = [
            RuleCandidate(
                id=uuid.uuid4().hex[:12],
                pattern=pattern,
                polarity=polarity,
                entry_ids=ids,
            )
            for (polarity, pattern), ids in groups.items()
            if len(ids) >= RULE_CANDIDATE_THRESHOLD
            and (polarity, pattern) not in existing
        ]
        if new:
            self._write("candidates.json", [*self.candidates(), *new])
        return new

    def accept_candidate(self, candidate_id: str, *, by_human: bool) -> RuleCandidate:
        """Move a candidate into the SOUL; only a human can accept."""
        if not by_human:
            raise PermissionError("a learned rule is accepted only by a human")
        all_c = self.candidates()
        cand = next((c for c in all_c if c.id == candidate_id), None)
        if cand is None:
            raise KeyError(candidate_id)
        soul = self._dir / "SOUL.md"
        if not soul.exists():
            raise FileNotFoundError(
                "duty SOUL does not exist; a human must create it first"
            )
        cand.status = "accepted"
        verb = "repeat" if cand.polarity == "positive" else "avoid repeating"
        rule = f"- Learned rule: {verb} the handling for pattern: {cand.pattern}"
        _atomic_write(
            soul, soul.read_text(encoding="utf-8").rstrip("\n") + "\n" + rule + "\n"
        )
        self._write("candidates.json", list[BaseModel](all_c))
        change = {
            "kind": "role_config_change",
            "role": "duty-coordinator",
            "rule_id": cand.id,
            "rule": rule,
            "ts": datetime.now(UTC).isoformat(),
        }
        log = self._dir / "config_changes.jsonl"
        with log.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(change, ensure_ascii=False) + "\n")
        return cand
