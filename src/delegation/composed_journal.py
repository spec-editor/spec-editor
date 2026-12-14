"""The ``team/composed`` journal: why every composed role exists, on disk.

COM-082 asks that each creation, change, switch-off and archiving of a
composed role leave a record, and says what the record holds: the moment, the
author of the decision (a Product Manager or a Project Manager — nobody else
composes roles), the role's name, the skills attached to it and the
justification — why the role was needed and which coverage gap it closes.
This module is that record (:class:`ComposedJournalEntry`) and the append-only
file it is kept in, beside ``agents.composed.yaml``
(:data:`COMPOSED_JOURNAL_FILE_NAME`).

Append-only is taken literally: :func:`append_entry` opens the file for
appending, writes one JSON line and never rewrites a line already there. That
is what makes the journal usable as the history of a role whose own record has
since changed — the ``RoleSpec`` in ``agents.composed.yaml`` is the role as it
is *now* (one record per role, rewritten in place), while the reason it was
composed, switched off or archived is only ever here. An archived role
therefore disappears from the tree and from ``select`` and stays fully visible
in the journal, which is what COM-082's «remains visible in the journal» means in
storage terms.

Each entry gets a :attr:`ComposedJournalEntry.seq` on append — monotonic from
1, one more than the last line's — and that number is what
:class:`~src.delegation.role_spec.RoleJournalRef` on the role points back at,
so a role and the decision behind it are linked in both directions.

Two fields cannot be left out, and leaving one out is a *write* error rather
than a record with a hole in it (:meth:`ComposedJournalEntry.assert_writable`,
called by :func:`append_entry` before anything touches the file):

justification
    A record that does not say which gap the role closes does not justify
    anything; a blank one is refused.
author
    A decision nobody signed cannot be reviewed. The author also carries the
    role that took the decision, and that role is one of
    :class:`ManagerRole` — a journal that accepted any author at all would
    not record «Product Manager or Project Manager» at all.

Reading is as strict as writing: a line that is not an object, carries a key
the schema does not know or a field of the wrong type raises
:class:`ComposedJournalError` instead of being skipped, since a dropped line
is a decision silently lost.

A justification in prose is not by itself a rationale a reader can work with
months later, so COM-080's two automatic decisions — the starting team formed
at ``init`` and the team revised on a coverage gap — carry three more fields
beside it: :attr:`~ComposedJournalEntry.trigger`, which of the two paths it
was (:class:`ComposedTrigger`, which also names archiving);
:attr:`~ComposedJournalEntry.required_skills`, what the decision had to cover;
and :attr:`~ComposedJournalEntry.diff` (:class:`RoleDiff`), what the role
gained and lost by it. Together with the moment and the resulting skills, that
is the whole of «every decision comes with a justification». They are
optional on the model, because the decisions taken outside those paths — a
deduplication merge, the owner's own switch — have no trigger to claim and no
gap to name, and a record that left the fields out is still a valid record.

COM-081 adds the other two decisions one task can come to, so that the whole
of «assembled / reused / escalated» is readable from one file rather
than from three: :attr:`ComposedAction.REUSED`, when a task was staffed by a
role composed earlier, and :attr:`ComposedAction.ESCALATED`, when the catalog
could not supply a competence and the task went to the owner instead. An
escalation names no role — none was created — so it is the one record whose
:attr:`~ComposedJournalEntry.role_name` is empty, and
:func:`entry_for_escalation` is how it is built. All three carry the task they
were taken over (:attr:`~ComposedJournalEntry.task` as it was worded and
:attr:`~ComposedJournalEntry.task_id` canonical, so records about one task can
be found however it was spelled the second time).

Recording a decision per task rather than per role makes the file grow with the
work, so it is bounded: :func:`rotate_journal` moves everything but the newest
:data:`JOURNAL_ROTATION_KEEP` records into the archive beside it
(:data:`COMPOSED_JOURNAL_ARCHIVE_FILE_NAME`) once the live file passes
:data:`JOURNAL_ROTATION_LIMIT`, and :func:`append_entry` does that on its own
after the line that crosses the limit. Rotation moves records, it never drops
one: an archived record is read back by asking for it
(``read_journal(..., include_archived=True)``), and the sequence numbers keep
running across the two files.

:func:`read_journal_page` is the reading side the Agents screen works from —
the journal filtered by role, by task and by action, newest first and in
pages, as :class:`JournalPage`.

Composing the role is :mod:`src.delegation.role_composer`'s work and storing
it is :mod:`src.delegation.role_store`'s; this module holds only the journal.




"""

from __future__ import annotations

import json
import os
from collections.abc import Iterable, Sequence
from enum import StrEnum
from pathlib import Path
from typing import Any, ClassVar

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    ValidationInfo,
    field_validator,
)

from src.delegation.role_composer import StrategyRationale
from src.delegation.role_spec import (
    COMPOSED_JOURNAL_KIND,
    RoleSpec,
    normalise_skill,
    task_key,
)
from src.journal.models import now_ts
from src.tracing import implements, implements_module

implements_module("COM-080", "COM-081", "COM-082")


__all__ = [
    "COMPOSED_JOURNAL_ARCHIVE_FILE_NAME",
    "COMPOSED_JOURNAL_FILE_NAME",
    "COMPOSED_JOURNAL_KIND",
    "JOURNAL_PAGE_LIMIT",
    "JOURNAL_ROTATION_KEEP",
    "JOURNAL_ROTATION_LIMIT",
    "ComposedAction",
    "ComposedJournalEntry",
    "ComposedJournalError",
    "ComposedTrigger",
    "DecisionAuthor",
    "JournalPage",
    "ManagerRole",
    "RoleDiff",
    "append_entry",
    "composed_journal_archive_path",
    "composed_journal_path",
    "entries_for_role",
    "entries_for_task",
    "entry_for_escalation",
    "entry_for_role",
    "filter_entries",
    "read_journal",
    "read_journal_page",
    "rotate_journal",
]

#: The append-only file the journal is kept in, beside ``agents.composed.yaml``.
COMPOSED_JOURNAL_FILE_NAME = "team-composed.jsonl"

#: Where :func:`rotate_journal` moves the records the live file has outgrown.
COMPOSED_JOURNAL_ARCHIVE_FILE_NAME = "team-composed.archive.jsonl"

#: How many records the live file may hold before :func:`append_entry` rotates.
JOURNAL_ROTATION_LIMIT = 1000

#: How many of the newest records rotation leaves in the live file.
JOURNAL_ROTATION_KEEP = 250

#: How many records a page of the reading API holds unless the caller says.
JOURNAL_PAGE_LIMIT = 50


@implements("COM-082")
class ManagerRole(StrEnum):
    """The roles that may decide about a composed role.

    COM-082 names two and no others: the Product Manager, who builds the
    team for the domain, and the Project Manager, who composes a role for one
    task. An author in any other role is refused on write.


    """

    #: Builds the team of roles for the domain.
    PRODUCT_MANAGER = "product-manager"
    #: Composes a specialised role for one task.
    PROJECT_MANAGER = "delivery-coordinator"


@implements("COM-081", "COM-082", "COM-109")
class ComposedAction(StrEnum):
    """What happened to the role — the four events COM-082 records, and back.

    :attr:`RESTORED` is the other half of :attr:`ARCHIVED`: archiving is
    reversible, so bringing a role back is a decision of its own and is
    written down like the rest. :attr:`MERGED` is the one deduplication takes
    (COM-109) — a decision about a composed role like any other, and the only
    record of where the role's work went, since the tombstone in
    ``agents.composed.yaml`` says the target but not why or by whom.

    :attr:`REUSED` and :attr:`ESCALATED` are COM-081's: the two ways a task can
    end without a role being composed for it and still leave a decision worth
    reading — the role composed earlier took the work again, or the competence
    could not be granted at all and the owner was asked instead.




    """

    #: The role did not exist and was composed.
    CREATED = "created"
    #: A role composed earlier took this task too; no second record was written.
    REUSED = "reused"
    #: No role was composed — a competence was missing from the catalog or
    #: blocked — and the task went to the owner with the reason. The one
    #: record that names no role.
    ESCALATED = "escalated"
    #: An existing role's skills, purpose or settings changed.
    UPDATED = "updated"
    #: The owner's switch went off; the record stays, ``select`` passes it over.
    DISABLED = "disabled"
    #: Archived for disuse; hidden from the tree, still here in the journal.
    ARCHIVED = "archived"
    #: Taken back out of the archive by its owner.
    RESTORED = "restored"
    #: Collapsed into another role by COM-109's deduplication: the record stays
    #: as a tombstone and the skills, and the references, move to that role.
    MERGED = "merged"


@implements("COM-080")
class ComposedTrigger(StrEnum):
    """What set the decision off — COM-080's two automatic paths, and archiving.

    COM-080 has the Product Manager change the team on two occasions and no
    others: at ``init``, where the starting team is formed for the domain
    (:attr:`INIT`), and at the ``select`` step of the ``delegate`` skill, where
    a required skill no role covers is a coverage gap to close
    (:attr:`COVERAGE_GAP`). Recording which of the two it was is what lets a
    reader tell a role the project started with from one the work asked for,
    months later and without replaying the cycle.

    :attr:`ARCHIVAL` is the third path the journal has to carry: a role taken
    out of play (or put back) is a decision about the team like the other two,
    and COM-082 keeps its history readable after the role has left the tree.

    A decision under none of these — a deduplication merge, the owner's plain
    switch — leaves the trigger unset rather than claiming one of them.


    """

    #: The starting team formed while the project was initialised.
    INIT = "init"
    #: ``select`` found a required skill no existing role covers.
    COVERAGE_GAP = "coverage-gap"
    #: The role was archived for disuse, or taken back out of the archive.
    ARCHIVAL = "archival"


@implements("COM-080")
class RoleDiff(BaseModel):
    """What the decision did to the role's skills: what it gained and lost.

    The «resulting role» half of a rationale. :attr:`added` on a newly composed
    role is everything it holds, since it held nothing before; on an extension
    it is exactly the skills the gap asked for, which is the difference a
    reader needs in order to see what the revision actually changed.
    :attr:`removed` is normally empty — the composer's extensions only add —
    and is kept because a recomposition that the catalog gate has since
    narrowed does drop skills, and that has to be visible.


    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Skills the role holds after the decision and did not hold before.
    added: tuple[str, ...] = ()
    #: Skills the role held before the decision and does not hold after.
    removed: tuple[str, ...] = ()

    @classmethod
    def between(cls, before: Sequence[str], after: Sequence[str]) -> RoleDiff:
        """The difference between the skills held before and after, canonical.

        Order follows ``after`` for the additions and ``before`` for the
        removals, so the diff reads in the order the role itself is written.
        """
        was = tuple(dict.fromkeys(filter(None, map(normalise_skill, before))))
        now = tuple(dict.fromkeys(filter(None, map(normalise_skill, after))))
        return cls(
            added=tuple(skill for skill in now if skill not in was),
            removed=tuple(skill for skill in was if skill not in now),
        )

    @property
    def is_empty(self) -> bool:
        """Whether the role's skills are the same before and after."""
        return not self.added and not self.removed

    def __str__(self) -> str:
        """``"+physics, +thermal"``, or ``"no change"`` for an empty diff."""
        parts = [f"+{skill}" for skill in self.added]
        parts += [f"-{skill}" for skill in self.removed]
        return ", ".join(parts) or "no change"


@implements("COM-082")
class ComposedJournalError(ValueError):
    """A journal record could not be written, or could not be read back.

    Both directions raise it: a record missing its justification or its
    author never reaches the file, and a line already in the file that does
    not match the schema is reported rather than skipped.


    """


@implements("COM-082")
class DecisionAuthor(BaseModel):
    """Who took the decision: a manager role, and which manager held it.

    :attr:`role` is the part COM-082 requires — Product Manager or Project
    Manager. :attr:`name` is the agent (or person) that acted in it, kept
    beside the role because one project runs more than one Project Manager.


    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    role: ManagerRole
    #: The agent key or person acting in that role; optional.
    name: str = ""

    def __str__(self) -> str:
        """``"delivery-coordinator"``, or ``"delivery-coordinator (pm-1)"`` with a name."""
        return f"{self.role.value} ({self.name})" if self.name.strip() else self.role


#: What each required field of a record is for, quoted back when it is absent.
_REQUIRED_FIELD_HELP: dict[str, str] = {
    "author": (
        "'author' is the manager whose decision this was — a Product Manager "
        "or a Project Manager"
    ),
    "justification": (
        "'justification' says why the role was needed and which coverage gap it closes"
    ),
}


@implements("COM-082")
class ComposedJournalEntry(BaseModel):
    """One ``team/composed`` record: a decision about a composed role.

    The five fields COM-082 names are :attr:`ts`, :attr:`author`,
    :attr:`role_name`, :attr:`skills` and :attr:`justification`;
    :attr:`action` says which of the four events it was, and :attr:`seq` is
    the address :func:`append_entry` gives the line once it is in the file.

    :attr:`author` and :attr:`justification` are the two a record cannot be
    written without — see :meth:`assert_writable`. They are nonetheless
    *optional on the model*, because a half-filled draft is exactly what the
    composer holds before it knows the justification; the refusal happens
    where it matters, at the file.

    Frozen, like the role it is about: an appended line is never edited, so a
    later decision is a later entry.


    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The keys a stored line may carry; anything else is a schema error.
    JSON_KEYS: ClassVar[frozenset[str]] = frozenset(
        {
            "seq",
            "ts",
            "kind",
            "action",
            "author",
            "role_name",
            "origin",
            "task",
            "task_id",
            "skills",
            "justification",
            "trigger",
            "required_skills",
            "diff",
            "decision",
        }
    )

    #: The keys a record cannot be written without.
    REQUIRED_KEYS: ClassVar[tuple[str, ...]] = ("author", "justification")

    #: The line's address in the file, assigned on append; ``None`` until then.
    seq: int | None = Field(default=None, ge=1)
    #: When the decision was taken, ISO-8601 UTC; stamped on append if blank.
    ts: str = ""
    #: The journal this record belongs to — always ``team/composed``.
    kind: str = COMPOSED_JOURNAL_KIND
    action: ComposedAction = ComposedAction.CREATED
    #: The manager whose decision this was.
    author: DecisionAuthor | None = None
    #: The composed role the decision is about, canonical like a role name.
    #: Empty on an escalation, which is the decision that composed no role.
    role_name: str = ""
    #: Where the composed role/agent came from (plan id, task ref, or RoleOrigin).
    origin: str = ""
    #: The task the decision was taken over, as it was worded (COM-081).
    task: str = ""
    #: That task canonically (:func:`~src.delegation.role_spec.task_key`), so
    #: the records about one task are found however it was spelled the second
    #: time. Derived from :attr:`task` when the caller does not give it, which
    #: is why the default is validated like a value that was.
    task_id: str = Field(default="", validate_default=True)
    #: The skills attached to the role at the moment of the decision.
    skills: tuple[str, ...] = ()
    #: Why the role was needed, and which coverage gap it closes.
    justification: str = ""
    #: Which of COM-080's paths took the decision; unset outside them.
    trigger: ComposedTrigger | None = None
    #: The skills the decision had to cover — the domain's, or the gap's.
    required_skills: tuple[str, ...] = ()
    #: What the decision did to the role's skills.
    diff: RoleDiff = RoleDiff()
    #: COM-108's rule as it was applied: the condition that fired and the
    #: numbers it fired on. Unset for the decisions taken without it — the
    #: starting team, the owner's switch, a deduplication merge.
    decision: StrategyRationale | None = None

    @field_validator("role_name")
    @classmethod
    def _canonical_role(cls, value: str) -> str:
        return normalise_skill(value)

    @field_validator("task")
    @classmethod
    def _one_line_task(cls, value: str) -> str:
        return " ".join(value.split())

    @field_validator("task_id")
    @classmethod
    def _canonical_task(cls, value: str, info: ValidationInfo) -> str:
        return task_key(value or info.data.get("task", ""))

    @field_validator("skills", "required_skills")
    @classmethod
    def _canonical_skills(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        seen: dict[str, None] = {}
        for skill in value:
            canonical = normalise_skill(skill)
            if canonical:
                seen.setdefault(canonical, None)
        return tuple(seen)

    @field_validator("kind")
    @classmethod
    def _own_kind(cls, value: str) -> str:
        if value != COMPOSED_JOURNAL_KIND:
            raise ValueError(
                f"a composed-role record is written under {COMPOSED_JOURNAL_KIND!r}, "
                f"got {value!r}"
            )
        return value

    @implements("COM-082")
    def assert_writable(self) -> None:
        """Raise :class:`ComposedJournalError` unless the record justifies itself.

        The two refusals COM-082 asks for: no author, or a justification that
        is blank (or only whitespace). Checked before the file is opened, so a
        record the journal would not accept leaves nothing behind.


        """
        missing = [
            field
            for field, value in (
                ("author", self.author),
                ("justification", self.justification),
            )
            if value is None or (isinstance(value, str) and not value.strip())
        ]
        if missing:
            raise ComposedJournalError(
                f"a {COMPOSED_JOURNAL_KIND} record about role "
                f"{self.role_name or '?'!r} cannot be written without "
                f"{', '.join(missing)}: "
                + "; ".join(_REQUIRED_FIELD_HELP[field] for field in missing)
            )

    def to_json_dict(self) -> dict[str, Any]:
        """The record as the one JSON object its line holds."""
        return {
            "seq": self.seq,
            "ts": self.ts,
            "kind": self.kind,
            "action": self.action.value,
            "author": (
                None
                if self.author is None
                else {"role": self.author.role.value, "name": self.author.name}
            ),
            "role_name": self.role_name,
            "origin": self.origin,
            "task": self.task,
            "task_id": self.task_id,
            "skills": list(self.skills),
            "justification": self.justification,
            "trigger": None if self.trigger is None else self.trigger.value,
            "required_skills": list(self.required_skills),
            "diff": {
                "added": list(self.diff.added),
                "removed": list(self.diff.removed),
            },
            "decision": (
                None if self.decision is None else self.decision.to_json_dict()
            ),
        }

    @classmethod
    @implements("COM-082")
    def from_json_dict(cls, data: Any) -> ComposedJournalEntry:
        """Read a record back, refusing anything the schema does not describe.

        An unknown key, an author that is not a mapping, a manager role the
        journal does not know, a field of the wrong type: each raises
        :class:`ComposedJournalError` rather than being dropped, since a line
        quietly skipped is a decision lost.


        """
        if not isinstance(data, dict):
            raise ComposedJournalError(
                f"a {COMPOSED_JOURNAL_KIND} record is a JSON object, "
                f"got {type(data).__name__}"
            )

        unknown = sorted(str(key) for key in data if key not in cls.JSON_KEYS)
        if unknown:
            raise ComposedJournalError(
                f"a {COMPOSED_JOURNAL_KIND} record has unknown keys: "
                f"{', '.join(unknown)}; the schema is: "
                f"{', '.join(sorted(cls.JSON_KEYS))}"
            )

        raw_author = data.get("author")
        if raw_author is not None and not isinstance(raw_author, dict):
            raise ComposedJournalError(
                "'author' is a mapping of role and name, got "
                f"{type(raw_author).__name__}"
            )

        raw_diff = data.get("diff")
        if raw_diff is not None and not isinstance(raw_diff, dict):
            raise ComposedJournalError(
                "'diff' is a mapping of added and removed skills, got "
                f"{type(raw_diff).__name__}"
            )

        raw_decision = data.get("decision")
        if raw_decision is not None and not isinstance(raw_decision, dict):
            raise ComposedJournalError(
                "'decision' is the applied rule with its numbers, got "
                f"{type(raw_decision).__name__}"
            )

        raw_trigger = data.get("trigger")
        # The enum validates the raw value; a missing role fails as ValueError.
        raw_role: Any = None if raw_author is None else raw_author.get("role")
        try:
            return cls(
                seq=data.get("seq"),
                ts=data.get("ts", "") or "",
                kind=data.get("kind", COMPOSED_JOURNAL_KIND) or COMPOSED_JOURNAL_KIND,
                action=ComposedAction(data.get("action", ComposedAction.CREATED.value)),
                author=(
                    None
                    if raw_author is None
                    else DecisionAuthor(
                        role=ManagerRole(raw_role),
                        name=raw_author.get("name", "") or "",
                    )
                ),
                role_name=data.get("role_name", "") or "",
                origin=data.get("origin", "") or "",
                task=data.get("task", "") or "",
                task_id=data.get("task_id", "") or "",
                skills=tuple(data.get("skills") or ()),
                justification=data.get("justification", "") or "",
                trigger=(None if raw_trigger is None else ComposedTrigger(raw_trigger)),
                required_skills=tuple(data.get("required_skills") or ()),
                diff=(
                    RoleDiff()
                    if raw_diff is None
                    else RoleDiff(
                        added=tuple(raw_diff.get("added") or ()),
                        removed=tuple(raw_diff.get("removed") or ()),
                    )
                ),
                decision=(
                    None
                    if raw_decision is None
                    else StrategyRationale.from_json_dict(raw_decision)
                ),
            )
        except (ValidationError, ValueError) as exc:
            raise ComposedJournalError(
                f"a {COMPOSED_JOURNAL_KIND} record does not match the schema: {exc}"
            ) from exc


@implements("COM-080", "COM-081", "COM-082", "COM-108")
def entry_for_role(
    role: RoleSpec,
    *,
    action: ComposedAction,
    author: DecisionAuthor,
    justification: str,
    ts: str = "",
    origin: str = "",
    task: str = "",
    trigger: ComposedTrigger | None = None,
    required_skills: Sequence[str] = (),
    previous_skills: Sequence[str] | None = None,
    decision: StrategyRationale | None = None,
) -> ComposedJournalEntry:
    """The record a decision about ``role`` is written as.

    The name and the skills are read off the role itself, so the journal says
    what the role actually held when the decision was taken rather than what
    the caller remembered about it. ``previous_skills`` are what it held just
    before, so the diff is computed here rather than by every caller: a
    composition passes the empty tuple (the role held nothing), an extension
    passes the role's skills as they stood. Left out altogether — by a decision
    that does not touch the skills, such as archiving — the diff stays empty
    rather than claiming the whole role as an addition.

    ``trigger`` and ``required_skills`` are the rest of COM-080's rationale —
    which path took the decision and what it had to cover — and are left unset
    by decisions taken outside those paths.

    ``decision`` is COM-108's rule as it was applied
    (:attr:`~src.delegation.role_composer.CompositionDecision.rationale`): the
    condition that made this a new role rather than one more skill on an
    existing one, and the numbers it fired on. A decision the rule did not take
    leaves it unset rather than recording a condition nobody applied.

    ``task`` is COM-081's reference: the task the decision was taken over,
    which a composition and a reuse both have and the team-wide decisions —
    the starting team, the owner's switch — do not.





    """
    return ComposedJournalEntry(
        ts=ts,
        action=action,
        author=author,
        role_name=role.name,
        origin=origin.strip(),
        task=task,
        skills=role.skill_names,
        justification=justification,
        trigger=trigger,
        required_skills=tuple(required_skills),
        diff=(
            RoleDiff()
            if previous_skills is None
            else RoleDiff.between(previous_skills, role.skill_names)
        ),
        decision=decision,
    )


@implements("COM-081", "COM-108")
def entry_for_escalation(
    task: str,
    *,
    author: DecisionAuthor,
    justification: str,
    ts: str = "",
    required_skills: Sequence[str] = (),
    decision: StrategyRationale | None = None,
) -> ComposedJournalEntry:
    """The record an escalation is written as — a decision that composed no role.

    COM-081's third outcome: «the role is not created, and the task is escalated
    to the owner with the reason». There is no role to read the name and the
    skills off, so the record carries the task it was taken over, the
    competences it would have needed (``required_skills``) and the reason the
    owner is being asked, and leaves
    :attr:`~ComposedJournalEntry.role_name` empty — which is also what keeps an
    escalation out of any role's history.

    ``decision`` is COM-108's rule when it ran before the escalation — the gap
    that would have made a new role, with its numbers — so an owner asked to
    intervene sees what the composer measured.



    """
    return ComposedJournalEntry(
        ts=ts,
        action=ComposedAction.ESCALATED,
        author=author,
        task=task,
        justification=justification,
        required_skills=tuple(required_skills),
        decision=decision,
    )


def composed_journal_path(project_path: str | Path) -> Path:
    """The journal file inside ``project_path``, beside ``agents.composed.yaml``."""
    return Path(project_path) / COMPOSED_JOURNAL_FILE_NAME


def composed_journal_archive_path(project_path: str | Path) -> Path:
    """The archive rotation moves outgrown records into, beside the journal."""
    return Path(project_path) / COMPOSED_JOURNAL_ARCHIVE_FILE_NAME


def _read_file(path: Path) -> list[ComposedJournalEntry]:
    """Every record of one journal file, in the order it was appended."""
    if not path.exists():
        return []

    entries: list[ComposedJournalEntry] = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            data = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ComposedJournalError(
                f"{path}: line {number} is not valid JSON: {exc}"
            ) from exc
        try:
            entries.append(ComposedJournalEntry.from_json_dict(data))
        except ComposedJournalError as exc:
            raise ComposedJournalError(f"{path}: line {number}: {exc}") from exc
    return entries


@implements("COM-081", "COM-082")
def read_journal(
    project_path: str | Path,
    *,
    include_archived: bool = False,
) -> tuple[ComposedJournalEntry, ...]:
    """Every record in the journal, in the order it was appended.

    An absent file is an empty journal, not an error — nothing has been
    composed yet. A line that is not valid JSON, or is JSON the schema does
    not describe, raises :class:`ComposedJournalError` naming the line.

    ``include_archived`` reads what :func:`rotate_journal` moved out as well,
    ahead of the live records, so the answer is the whole history rather than
    the part that has not rotated yet. A record present in both files — which
    is what a crash in the middle of a rotation leaves, since the archive is
    written before the live file is shortened — is returned once.



    """
    live = _read_file(composed_journal_path(project_path))
    if not include_archived:
        return tuple(live)

    seen = {entry.seq for entry in live if entry.seq is not None}
    archived = [
        entry
        for entry in _read_file(composed_journal_archive_path(project_path))
        if entry.seq is None or entry.seq not in seen
    ]
    return tuple(archived + live)


@implements("COM-081", "COM-082")
def append_entry(
    project_path: str | Path,
    entry: ComposedJournalEntry,
    *,
    rotation_limit: int = JOURNAL_ROTATION_LIMIT,
    rotation_keep: int = JOURNAL_ROTATION_KEEP,
) -> ComposedJournalEntry:
    """Append ``entry`` to the journal and return it as it was stored.

    The stored record differs from the one passed in by two fields the file
    assigns: :attr:`~ComposedJournalEntry.seq`, one more than the last line's,
    and :attr:`~ComposedJournalEntry.ts`, stamped now when the caller left it
    blank (a caller that knows when the decision was taken keeps its own).
    The returned record is what a role's
    :class:`~src.delegation.role_spec.RoleJournalRef` points at.

    The record is validated first (:meth:`ComposedJournalEntry.assert_writable`)
    so a record without an author or without a justification never reaches the
    file. Nothing already in the file is read for anything but the next number
    and nothing is rewritten: the write is one ``"a"``-mode line, flushed and
    fsynced, which is also why a crash can lose the last decision but never a
    previous one.

    Once the line is down, the file is rotated if it has outgrown
    ``rotation_limit`` (:func:`rotate_journal`): the write itself is never
    delayed by the rotation and never fails because of one — a journal that
    could not be shortened is a long journal, not a lost decision.



    """
    entry.assert_writable()

    path = composed_journal_path(project_path)
    stored = entry.model_copy(
        update={"seq": _next_seq(project_path), "ts": entry.ts.strip() or now_ts()}
    )

    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(stored.to_json_dict(), ensure_ascii=False) + "\n")
        handle.flush()
        os.fsync(handle.fileno())

    rotate_journal(project_path, limit=rotation_limit, keep=rotation_keep)
    return stored


def _highest_seq(path: Path) -> int:
    """The highest ``seq`` stored in one journal file; 0 when it holds none."""
    if not path.exists():
        return 0
    highest = 0
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            seq = json.loads(line).get("seq")
        except (json.JSONDecodeError, AttributeError):
            continue
        if isinstance(seq, int) and seq > highest:
            highest = seq
    return highest


def _next_seq(project_path: str | Path) -> int:
    """One more than the highest ``seq`` of the journal; 1 for an empty one.

    Read off the files rather than kept in memory, so two processes appending
    to the same journal do not both believe they are writing line 5 — and so
    a journal is picked up where it was left after a restart. The archive
    counts too: rotation may have moved every live record out, and numbering
    that started again from 1 would give two decisions the same address.
    """
    return (
        max(
            _highest_seq(composed_journal_path(project_path)),
            _highest_seq(composed_journal_archive_path(project_path)),
        )
        + 1
    )


@implements("COM-081")
def rotate_journal(
    project_path: str | Path,
    *,
    limit: int = JOURNAL_ROTATION_LIMIT,
    keep: int = JOURNAL_ROTATION_KEEP,
) -> int:
    """Move all but the newest ``keep`` records into the archive; count them.

    The journal grows with the work once every task leaves a record in it
    (COM-081), so it is bounded rather than unbounded: a live file holding
    more than ``limit`` records keeps its newest ``keep`` and the rest go to
    :func:`composed_journal_archive_path`, which is appended to and never
    rewritten. A file at or under the limit is left alone and ``0`` comes back.

    Nothing is dropped and nothing is renumbered — an archived record is read
    by ``read_journal(..., include_archived=True)`` and keeps the ``seq`` a
    role's :class:`~src.delegation.role_spec.RoleJournalRef` points at. The
    archive is written and fsynced *before* the live file is shortened, so a
    crash in between duplicates a record rather than losing it, and the
    duplicate is dropped on read.


    """
    if limit < 1:
        raise ValueError(f"a journal holds at least one record, got limit={limit}")
    if keep < 0:
        raise ValueError(f"rotation keeps no fewer than no records, got keep={keep}")
    keep = min(keep, limit)

    path = composed_journal_path(project_path)
    if not path.exists():
        return 0
    lines = [
        line for line in path.read_text(encoding="utf-8").splitlines() if line.strip()
    ]
    if len(lines) <= limit:
        return 0

    cut = len(lines) - keep
    moved, kept = lines[:cut], lines[cut:]

    archive = composed_journal_archive_path(project_path)
    archive.parent.mkdir(parents=True, exist_ok=True)
    with archive.open("a", encoding="utf-8") as handle:
        handle.write("".join(line + "\n" for line in moved))
        handle.flush()
        os.fsync(handle.fileno())

    temporary = path.with_name(path.name + ".rotating")
    temporary.write_text("".join(line + "\n" for line in kept), encoding="utf-8")
    os.replace(temporary, path)
    return len(moved)


@implements("COM-082")
def entries_for_role(
    entries: Iterable[ComposedJournalEntry],
    role_name: str,
    *,
    actions: Sequence[ComposedAction] = (),
) -> tuple[ComposedJournalEntry, ...]:
    """The records about one role, in journal order, however its name is spelled.

    This is how an archived role stays visible: its record is gone from the
    tree and from ``select``, and every decision ever taken about it is still
    here, including the archiving itself. ``actions`` narrows the answer to
    particular decisions when the caller wants only those.


    """
    wanted = normalise_skill(role_name)
    kinds = set(actions)
    return tuple(
        entry
        for entry in entries
        if entry.role_name == wanted and (not kinds or entry.action in kinds)
    )


@implements("COM-081")
def entries_for_task(
    entries: Iterable[ComposedJournalEntry],
    task: str,
    *,
    actions: Sequence[ComposedAction] = (),
) -> tuple[ComposedJournalEntry, ...]:
    """The records about one task, in journal order, however it was worded.

    The other half of COM-081's reference: what happened when this task came
    up — composed the first time, reused the second, escalated when a
    competence it needed was blocked. Matched on
    :attr:`~ComposedJournalEntry.task_id`, so a task worded differently the
    second time answers the same question.


    """
    wanted = task_key(task)
    kinds = set(actions)
    return tuple(
        entry
        for entry in entries
        if entry.task_id == wanted and (not kinds or entry.action in kinds)
    )


@implements("COM-081")
def filter_entries(
    entries: Iterable[ComposedJournalEntry],
    *,
    role: str = "",
    task: str = "",
    actions: Sequence[ComposedAction] = (),
) -> tuple[ComposedJournalEntry, ...]:
    """The records matching every filter given, in journal order.

    Each filter left empty matches everything, so the three narrow the journal
    together: the decisions about one role, over one task, of one kind. Both
    names are matched canonically, like everywhere else.


    """
    wanted_role = normalise_skill(role)
    wanted_task = task_key(task)
    kinds = set(actions)
    return tuple(
        entry
        for entry in entries
        if (not wanted_role or entry.role_name == wanted_role)
        and (not wanted_task or entry.task_id == wanted_task)
        and (not kinds or entry.action in kinds)
    )


@implements("COM-081")
class JournalPage(BaseModel):
    """One page of the journal, as the Agents screen reads it.

    :attr:`total` is how many records matched the filters, not how many are on
    the page, so a UI can show «25 of 310» without reading the rest.


    """

    model_config = ConfigDict(frozen=True)

    entries: tuple[ComposedJournalEntry, ...] = ()
    #: How many records matched the filters, before the page was cut out.
    total: int = 0
    offset: int = 0
    #: How many records the page may hold; ``0`` means all of them.
    limit: int = 0
    #: Whether the archived records were read as well.
    include_archived: bool = False
    #: Whether the newest record comes first.
    newest_first: bool = True

    @property
    def has_more(self) -> bool:
        """Whether records matching the filters follow this page."""
        return self.offset + len(self.entries) < self.total


@implements("COM-081")
def read_journal_page(
    project_path: str | Path,
    *,
    role: str = "",
    task: str = "",
    actions: Sequence[ComposedAction] = (),
    include_archived: bool = False,
    limit: int = JOURNAL_PAGE_LIMIT,
    offset: int = 0,
    newest_first: bool = True,
) -> JournalPage:
    """Read the journal for a UI: filtered, ordered and cut into a page.

    The reading side COM-081 asks for. The filters are
    :func:`filter_entries`'; the order is newest-first by default, which is
    the order a screen showing «why does this role exist» wants; and ``limit``
    bounds the answer, so a journal that has been running for months does not
    have to cross the tool boundary whole. ``limit=0`` asks for every match.

    Archived records are left out unless ``include_archived`` asks for them —
    the same filter the Agents tree applies to archived roles, applied to the
    records rotation has moved out.


    """
    if limit < 0:
        raise ValueError(f"a page holds no fewer than no records, got limit={limit}")
    if offset < 0:
        raise ValueError(
            f"a page starts no earlier than the first record, got offset={offset}"
        )

    matching = filter_entries(
        read_journal(project_path, include_archived=include_archived),
        role=role,
        task=task,
        actions=actions,
    )
    ordered = tuple(reversed(matching)) if newest_first else matching
    window = ordered[offset:] if limit == 0 else ordered[offset : offset + limit]
    return JournalPage(
        entries=window,
        total=len(ordered),
        offset=offset,
        limit=limit,
        include_archived=include_archived,
        newest_first=newest_first,
    )
