"""Denylist of adaptation edits already rejected or rolled back (COM-103).

Background reflection proposes exactly one candidate change per failing
task class — either a new rule for a role's ``## learned`` section or a
pointed edit of a skill instruction. It must not propose again what the
system has already refused, so every refusal is written down here and the
resulting list is handed back to the next reflection.

Two refusals count: a candidate that acceptance-by-replay turned down
(``rejected``) and a change that was applied and later reverted on live
statistics (``rolled_back``).

Identity is the *normalized fingerprint* of the edit text, not the text
itself: the same rule reproposed with different wrapping — a list bullet,
a ``(origin=…, score=…)`` suffix from the SOUL rendering, typographic
quotes, different case or line breaks — is the same edit, and matching it
is what keeps reflection from looping. Normalization is deliberately
conservative: it drops presentation, never words, so two edits that say
different things keep different fingerprints.

An entry is keyed by ``(kind, target, fingerprint)`` — the same rule text
denied for one role says nothing about another role, and a skill edit is
denied for the skill it was written against.

@implements COM-103
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections.abc import Iterator
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path

from pydantic import BaseModel, ConfigDict, model_validator

#: Length of the hex fingerprint kept on an entry. A truncated SHA-256:
#: long enough that two different edits never collide in a denylist that
#: holds tens of rules, short enough to stay readable in a journal payload
#: and in the list handed to reflection.
FINGERPRINT_LENGTH = 16

__all__ = [
    "FINGERPRINT_LENGTH",
    "AdaptationCandidate",
    "AdaptationKind",
    "RejectedAdaptation",
    "RejectedAdaptationStore",
    "RejectionReason",
    "fingerprint",
    "is_same_edit",
    "normalize_text",
]


class AdaptationKind(StrEnum):
    """What the proposed edit changes.

    The two shapes COM-103 allows a reflection to propose: a rule for the
    ``## learned`` section of a role's SOUL, or a pointed edit of one
    skill instruction.
    """

    LEARNED_RULE = "learned_rule"
    SKILL_EDIT = "skill_edit"


class RejectionReason(StrEnum):
    """Why the edit is denied.

    ``REJECTED`` — acceptance by replay turned the candidate down before
    it was ever applied. ``ROLLED_BACK`` — it was applied and then
    reverted on live statistics. Both bar the edit from being proposed
    again; they are kept apart because they carry different evidence
    about the edit.
    """

    REJECTED = "rejected"
    ROLLED_BACK = "rolled_back"


# A leading markdown list marker: "- ", "* ", "+ ", "• ", "1. ", "2) ".
_BULLET_RE = re.compile(r"^(?:[-*+•]|\d+[.)])\s+")

# The trailing annotation the SOUL writer renders after a learned rule,
# e.g. " (origin=output_format_error, score=2)" — bookkeeping, not text.
_ANNOTATION_RE = re.compile(r"\s*\((?:[^()]*\b(?:origin|score)=)[^()]*\)\s*$")

# Typographic characters NFKC leaves alone but that carry no meaning of
# their own: an edit retyped with smart quotes is the same edit.
_PUNCTUATION_MAP = str.maketrans(
    {
        "“": '"',
        "”": '"',
        "„": '"',
        "«": '"',
        "»": '"',
        "‘": "'",
        "’": "'",
        "–": "-",
        "—": "-",
    }
)

#: Punctuation stripped from the end of the normalized text. A rule with
#: a full stop and the same rule without one are the same rule.
_TRAILING_PUNCTUATION = ".;:!,"


def normalize_text(text: str) -> str:
    """The comparable form of an edit's text.

    Pure function. Applies, in order: Unicode NFKC, typographic
    punctuation folded to ASCII, a leading list marker removed, a
    trailing ``(origin=…, score=…)`` annotation removed, all whitespace
    runs (including line breaks) collapsed to single spaces, case folded,
    surrounding quotes and trailing sentence punctuation stripped.

    Words are never removed or reordered, so normalization cannot make
    two edits that say different things look alike.
    """

    normalized = unicodedata.normalize("NFKC", text).translate(_PUNCTUATION_MAP)
    normalized = _BULLET_RE.sub("", normalized.strip())
    normalized = _ANNOTATION_RE.sub("", normalized)
    normalized = " ".join(normalized.split()).casefold()
    return normalized.strip("\"'").rstrip(_TRAILING_PUNCTUATION).strip()


def fingerprint(text: str) -> str:
    """The fingerprint of an edit: a truncated SHA-256 of :func:`normalize_text`.

    Stable across runs and processes (no salt, no ``hash()``), so a
    fingerprint written to the denylist today still matches the same edit
    proposed tomorrow.
    """

    digest = hashlib.sha256(normalize_text(text).encode("utf-8")).hexdigest()
    return digest[:FINGERPRINT_LENGTH]


class AdaptationCandidate(BaseModel):
    """One edit a reflection proposes, before anything is decided about it."""

    model_config = ConfigDict(extra="forbid")

    kind: AdaptationKind
    #: Whose memory the edit touches: the role id for a learned rule, the
    #: skill name for a skill-instruction edit.
    target: str
    text: str

    @property
    def fingerprint(self) -> str:
        """The normalized fingerprint of :attr:`text`."""

        return fingerprint(self.text)


class RejectedAdaptation(BaseModel):
    """One denied edit: what it was, whose it was, why it is denied.

    ``fingerprint`` is derived from ``text`` on every construction —
    including when an entry is read back from disk — so a stored entry can
    never disagree with the current normalization, and an entry written by
    an older version of this module is matched by today's rules.
    """

    model_config = ConfigDict(extra="forbid")

    kind: AdaptationKind
    target: str
    text: str
    fingerprint: str = ""
    reason: RejectionReason

    # ── versions in force when the edit was denied ──
    #: SOUL version of the role the edit was proposed against.
    soul_version: str | None = None
    #: Version of the skill instruction the edit was proposed against.
    skill_version: str | None = None

    #: Task class the reflection that proposed the edit was looking at.
    task_class: str | None = None
    #: Source of the refusal (replay evaluation id, journal event, run).
    source: str | None = None
    #: When the edit was first denied, ISO-8601 UTC.
    recorded_at: str | None = None

    @model_validator(mode="after")
    def _derive_fingerprint(self) -> RejectedAdaptation:
        self.fingerprint = fingerprint(self.text)
        return self

    @property
    def key(self) -> tuple[str, str, str]:
        """The unique key of the entry."""

        return (self.kind.value, self.target, self.fingerprint)


def is_same_edit(candidate: AdaptationCandidate, entry: RejectedAdaptation) -> bool:
    """Whether ``candidate`` is the edit ``entry`` denies.

    Pure function, and the single definition of "already refused": same
    kind, same target, same normalized fingerprint.
    """

    return (
        candidate.kind == entry.kind
        and candidate.target == entry.target
        and candidate.fingerprint == entry.fingerprint
    )


class RejectedAdaptationStore:
    """The denylist: one entry per ``(kind, target, fingerprint)``.

    :meth:`reject` and :meth:`roll_back` are the write API — the two ways
    an edit ends up denied. Both are idempotent on the key: recording the
    same edit twice keeps one entry, the first ``recorded_at``, and the
    most recent reason and versions (an edit first rejected and later,
    after being reproposed and applied, rolled back is one denied edit
    with the newer evidence on it).

    :meth:`find` answers "has this candidate already been refused?" for
    one candidate; :meth:`entries` produces the list handed to the next
    reflection.

    With ``path`` given the store is backed by a JSONL file, rewritten in
    key order after every change so two runs over the same entries
    produce byte-identical files.
    """

    def __init__(self, path: str | Path | None = None) -> None:
        self._entries: dict[tuple[str, str, str], RejectedAdaptation] = {}
        self._path = Path(path) if path is not None else None
        if self._path is not None and self._path.exists():
            self._load()

    # ── reading ──

    def __len__(self) -> int:
        return len(self._entries)

    def __iter__(self) -> Iterator[RejectedAdaptation]:
        return iter(self.entries())

    def entries(
        self,
        *,
        kind: AdaptationKind | None = None,
        target: str | None = None,
    ) -> list[RejectedAdaptation]:
        """Denied edits in key order, optionally narrowed to one kind/target.

        This is what reflection is given: with ``target`` set, the edits
        already refused for that role or skill.
        """

        selected = [self._entries[key] for key in sorted(self._entries)]
        if kind is not None:
            selected = [entry for entry in selected if entry.kind == kind]
        if target is not None:
            selected = [entry for entry in selected if entry.target == target]
        return selected

    def find(self, candidate: AdaptationCandidate) -> RejectedAdaptation | None:
        """The entry denying ``candidate``, or ``None`` if it is free to propose."""

        return self._entries.get(
            (candidate.kind.value, candidate.target, candidate.fingerprint)
        )

    def is_denied(self, candidate: AdaptationCandidate) -> bool:
        """Whether ``candidate`` repeats an edit already rejected or rolled back."""

        return self.find(candidate) is not None

    # ── writing ──

    def reject(
        self,
        candidate: AdaptationCandidate,
        *,
        soul_version: str | None = None,
        skill_version: str | None = None,
        task_class: str | None = None,
        source: str | None = None,
        recorded_at: str | None = None,
    ) -> RejectedAdaptation:
        """Deny ``candidate`` because acceptance by replay turned it down."""

        return self._record(
            candidate,
            RejectionReason.REJECTED,
            soul_version=soul_version,
            skill_version=skill_version,
            task_class=task_class,
            source=source,
            recorded_at=recorded_at,
        )

    def roll_back(
        self,
        candidate: AdaptationCandidate,
        *,
        soul_version: str | None = None,
        skill_version: str | None = None,
        task_class: str | None = None,
        source: str | None = None,
        recorded_at: str | None = None,
    ) -> RejectedAdaptation:
        """Deny ``candidate`` because it was applied and then reverted."""

        return self._record(
            candidate,
            RejectionReason.ROLLED_BACK,
            soul_version=soul_version,
            skill_version=skill_version,
            task_class=task_class,
            source=source,
            recorded_at=recorded_at,
        )

    def _record(
        self,
        candidate: AdaptationCandidate,
        reason: RejectionReason,
        *,
        soul_version: str | None = None,
        skill_version: str | None = None,
        task_class: str | None = None,
        source: str | None = None,
        recorded_at: str | None = None,
    ) -> RejectedAdaptation:
        entry = RejectedAdaptation(
            kind=candidate.kind,
            target=candidate.target,
            text=candidate.text,
            reason=reason,
            soul_version=soul_version,
            skill_version=skill_version,
            task_class=task_class,
            recorded_at=recorded_at or _now_ts(),
            source=source,
        )
        existing = self._entries.get(entry.key)
        if existing is not None:
            entry = entry.model_copy(update={"recorded_at": existing.recorded_at})
        self._entries[entry.key] = entry
        self._save()
        return entry

    # ── persistence ──

    def _load(self) -> None:
        assert self._path is not None
        for line in self._path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            entry = RejectedAdaptation.model_validate(json.loads(line))
            self._entries[entry.key] = entry

    def _save(self) -> None:
        if self._path is None:
            return
        self._path.parent.mkdir(parents=True, exist_ok=True)
        lines = [
            json.dumps(
                entry.model_dump(mode="json"), ensure_ascii=False, sort_keys=True
            )
            for entry in self.entries()
        ]
        self._path.write_text(
            "\n".join(lines) + "\n" if lines else "", encoding="utf-8"
        )


def _now_ts() -> str:
    """Current UTC time, same canonical ISO-8601 shape the journal uses."""

    dt = datetime.now(UTC)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"
