"""COM-052's one gateway every external-skill activation goes through.

Quarantine and the scan
(:meth:`~skills_memory.api.SkillsMemoryService.connect_external_skill`) put
a candidate on the record; they never take it off. Taking it off — making
a discovered skill attachable to a composed role — happens here and nowhere
else:

* :meth:`SkillActivationGate.request_approval` puts the board question a
  human answers, carrying the scan results the decision is made on (source,
  verdict, findings, content hash, scan time) straight out of the lock file;
* :meth:`SkillActivationGate.activate` is the only writer of a candidate's
  :class:`~skills_memory.quarantine.SkillActivation`, and it writes one
  only after the scan verdict, the artifact's hash and the human's answered
  question have all been checked.

What makes it *the* gateway rather than one path among several is where the
activation is kept. It is in the project's skills lock file, next to the hash
it was given for, and :func:`~src.delegation.skill_catalog_service.load_catalog`
reads a lock-file candidate as quarantined until that record exists — so no
mark in ``skills.security.yaml``, the project's own settings file, lifts an
external candidate out of quarantine. A caller that approves the name in the
policy and never comes here gets a skill that is still refused by the gate.

It lives next to the catalog gate rather than inside :mod:`skills_memory`
because it is where the board (:class:`~src.agents.questions.QuestionList`),
the project's security marks and the lock file meet, and MOD-013 still holds:
the gateway itself stores nothing about a skill: the one write it makes goes
through :meth:`~skills_memory.quarantine.SkillLockStore.record_activation`,
that module's own writer.

The refusals, in the order the gateway takes them
(:class:`ActivationRefusal`), each raised as
:class:`~skills_memory.errors.SkillActivationRefusedError` and journaled
before the error leaves:

1. :attr:`~ActivationRefusal.DANGEROUS` — the scan condemned it. Taken first,
   read off the lock file rather than off the policy, so neither a human's
   approval nor any permissive setting (``safe``/``approved`` on the same
   name) can get past it. This is the one refusal COM-052 calls
   «not bypassable by approval or by configuration», and it also refuses to *ask*
   for approval: a question nobody may act on is not put on the board.
2. :attr:`~ActivationRefusal.NOT_QUARANTINED` — no lock entry, so nothing was
   ever scanned under this name and there is nothing to activate.
3. :attr:`~ActivationRefusal.ARTIFACT_MISSING` and
   :attr:`~ActivationRefusal.CONTENT_CHANGED` — the quarantined copy is gone,
   or no longer hashes to what the lock file recorded. The hash check is what
   a re-activation is for: an approval is an approval of one artifact, not of
   a name.
4. :attr:`~ActivationRefusal.NOT_APPROVED` — no answered board question
   approving this candidate's hash. The default outcome: silence is not
   approval.


"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, NoReturn

from src.agents.questions import Question, QuestionList
from src.delegation.role_spec import SkillScanVerdict, normalise_skill
from src.delegation.skill_catalog_service import load_policy
from src.extensions.symbols import plugin_symbol
from src.tracing import implements, implements_module

implements_module("COM-052")


logger = logging.getLogger(__name__)


def _quarantine(name: str) -> Any:
    """A class or function of the skills-memory plugin's quarantine module."""
    return plugin_symbol("skills_memory.quarantine", name)


__all__ = [
    "ACTIVATION_QUESTION_KIND",
    "APPROVE_ANSWER",
    "REJECT_ANSWER",
    "SKILL_ACTIVATED_KIND",
    "SKILL_ACTIVATION_REFUSED_KIND",
    "SKILL_ACTIVATION_REQUESTED_KIND",
    "ActivationRefusal",
    "SkillActivationGate",
]

#: Marks a board question as this gateway's own, on the question's context —
#: how :meth:`SkillActivationGate.activate` tells an approval of an external
#: skill from any other question a human has answered.
ACTIVATION_QUESTION_KIND = "external_skill_activation"

#: The answer that approves a candidate. Matched exactly (case-insensitively):
#: anything else on an answered question is not an approval.
APPROVE_ANSWER = "approve"

#: The answer that keeps a candidate in quarantine.
REJECT_ANSWER = "reject"

SKILL_ACTIVATION_REQUESTED_KIND = "delegation/skill-activation-requested"
SKILL_ACTIVATED_KIND = "delegation/skill-activated"
SKILL_ACTIVATION_REFUSED_KIND = "delegation/skill-activation-refused"

#: Who the board question is asked on behalf of when the caller names nobody.
DEFAULT_REQUESTING_AGENT = "skill-curator"


@implements("COM-052")
class ActivationRefusal(StrEnum):
    """Why COM-052's gateway kept a candidate in quarantine."""

    #: The scan condemned it; no approval and no setting lifts this one.
    DANGEROUS = "dangerous"
    #: No lock-file record: nothing was scanned under this name.
    NOT_QUARANTINED = "not_quarantined"
    #: The quarantined copy of the artifact is not on disk.
    ARTIFACT_MISSING = "artifact_missing"
    #: The artifact no longer hashes to what was recorded and approved.
    CONTENT_CHANGED = "content_changed"
    #: No human has approved this candidate on the board.
    NOT_APPROVED = "not_approved"


@implements("COM-052")
class SkillActivationGate:
    """The single gateway between quarantine and the catalog (COM-052).

    Holds a project path and the question list the board is kept in; both
    :meth:`request_approval` and :meth:`activate` read the project's lock
    file fresh on every call, so a candidate re-scanned between the question
    and the answer is judged on its current record rather than on the one the
    gateway happened to load first.


    """

    def __init__(
        self,
        project_path: str | Path,
        *,
        questions: QuestionList | None = None,
    ) -> None:
        self._project_path = Path(project_path)
        self._questions = questions or QuestionList(self._project_path)
        self._lock = _quarantine("SkillLockStore")(self._project_path)

    # ── the board question ──────────────────────────────────────────

    @implements("COM-052")
    def request_approval(
        self, name: str, *, agent: str = DEFAULT_REQUESTING_AGENT
    ) -> Question:
        """Ask a human to approve the quarantined candidate ``name``.

        The question carries the scan results themselves — verdict, every
        finding, the source it came from, the content hash and when it was
        scanned — because that is what COM-052 says the human decides on, and
        the hash goes into the question's context so
        :meth:`activate` can tell later whether the artifact it is about to
        activate is the one this answer was about.

        A candidate the scan condemned is refused here rather than asked
        about: no answer to the question could activate it, so putting it on
        the board would only invite an approval that the gateway must then
        ignore.


        """
        canonical = normalise_skill(name)
        entry = self._entry(canonical)
        self._refuse_dangerous(canonical, entry)

        question = self._questions.ask(
            agent,
            self._question_text(entry),
            [APPROVE_ANSWER, REJECT_ANSWER],
            context={
                "kind": ACTIVATION_QUESTION_KIND,
                "skill": entry.name,
                "source": entry.source,
                "verdict": entry.verdict.value,
                "content_hash": entry.content_hash,
                "scanned_at": entry.scanned_at.isoformat(),
                "findings": [finding.describe() for finding in entry.findings],
            },
            audience="team",
        )
        self._journal(
            SKILL_ACTIVATION_REQUESTED_KIND,
            {
                "skill": entry.name,
                "question_id": question.id,
                "verdict": entry.verdict.value,
                "content_hash": entry.content_hash,
                "findings": len(entry.findings),
            },
        )
        return question

    # ── the gateway itself ──────────────────────────────────────────

    @implements("COM-052")
    def activate(self, name: str) -> Any:
        """Take ``name`` out of quarantine, or refuse and leave it there.

        Every check in :class:`ActivationRefusal`'s order, then one write: the
        candidate's :class:`~skills_memory.quarantine.SkillActivation` in
        the project's lock file, which is what the catalog gate reads as
        approval. Nothing is copied into the active catalog — the record is
        the connection.

        Re-activating an unchanged candidate returns the activation it already
        has, but only after the artifact has been re-hashed against the lock
        file: if the file behind the name changed, the earlier approval does
        not carry over to the new content.


        """
        canonical = normalise_skill(name)
        entry = self._entry(canonical)
        self._refuse_dangerous(canonical, entry)
        self._verify_hash(entry)

        if entry.activation is not None:
            return entry.activation

        activation = _quarantine("SkillActivation")(
            question_id=self._approving_question(entry).id,
            answer=APPROVE_ANSWER,
            content_hash=entry.content_hash,
            activated_at=datetime.now(UTC),
        )
        self._lock.record_activation(entry.name, activation)
        self._journal(
            SKILL_ACTIVATED_KIND,
            {
                "skill": entry.name,
                "question_id": activation.question_id,
                "verdict": entry.verdict.value,
                "content_hash": entry.content_hash,
                "source": entry.source,
            },
        )
        return activation

    # ── the checks, one refusal each ────────────────────────────────

    def _entry(self, name: str) -> Any:
        """The candidate's lock-file record, or refuse: nothing was scanned."""
        entry = self._lock.load().entries.get(name)
        if entry is None:
            self._refuse(
                name,
                ActivationRefusal.NOT_QUARANTINED,
                f"{name!r} has no entry in the skills lock file: nothing was "
                "quarantined and scanned under that name, so there is nothing "
                "to activate",
            )
        return entry

    @implements("COM-052")
    def _refuse_dangerous(self, name: str, entry: Any) -> None:
        """Refuse a condemned candidate, whatever the policy says about it.

        The scan's own verdict is read from the lock file first, so a project
        that also marked the name ``safe`` and ``approved`` in
        ``skills.security.yaml`` — the most permissive configuration that file
        can hold — changes nothing. A name the project itself marked dangerous
        is refused the same way, since that mark is a human's verdict too.


        """
        policy_verdict = load_policy(self._project_path).verdict_for(name)
        if SkillScanVerdict.DANGEROUS not in (entry.verdict, policy_verdict):
            return
        found = "; ".join(finding.describe() for finding in entry.findings)
        self._refuse(
            name,
            ActivationRefusal.DANGEROUS,
            f"{name!r} is scanned dangerous"
            + (f" ({found})" if found else "")
            + "; no human approval and no project setting activates it",
        )

    @implements("COM-052")
    def _verify_hash(self, entry: Any) -> None:
        """Check the quarantined artifact still hashes to the recorded hash."""
        artifact = _quarantine("quarantined_artifact")(
            self._project_path, entry.content_hash
        )
        if artifact is None:
            self._refuse(
                entry.name,
                ActivationRefusal.ARTIFACT_MISSING,
                f"the quarantined copy of {entry.name!r} "
                f"({entry.content_hash}) is not in the quarantine directory",
            )
        actual = _quarantine("content_hash")(artifact.read_text(encoding="utf-8"))
        if actual != entry.content_hash:
            self._refuse(
                entry.name,
                ActivationRefusal.CONTENT_CHANGED,
                f"the quarantined copy of {entry.name!r} hashes to {actual} "
                f"but the lock file recorded {entry.content_hash}: the "
                "artifact changed after it was scanned",
            )

    @implements("COM-052")
    def _approving_question(self, entry: Any) -> Question:
        """The human's answered approval of this candidate's hash.

        A question answered for a different hash is not one: the candidate
        was re-scanned since, and the approval was given for content that is
        no longer what would be activated.


        """
        answered = [
            question
            for question in self._questions.list_answered()
            if self._is_activation_question(question, entry.name)
        ]
        approvals = [
            question
            for question in answered
            if question.answer.strip().lower() == APPROVE_ANSWER
        ]
        for question in reversed(approvals):
            if question.context.get("content_hash") == entry.content_hash:
                return question
        if approvals:
            self._refuse(
                entry.name,
                ActivationRefusal.CONTENT_CHANGED,
                f"{entry.name!r} was approved for content hash "
                f"{approvals[-1].context.get('content_hash')} but now hashes "
                f"to {entry.content_hash}: the approval does not carry over "
                "to the re-scanned artifact",
            )
        open_questions = [
            question
            for question in self._questions.list_open()
            if self._is_activation_question(question, entry.name)
        ]
        if answered:
            detail = f"the last answer was {answered[-1].answer!r}"
        elif open_questions:
            detail = f"question {open_questions[-1].id} is still open"
        else:
            detail = "no approval question has been asked yet"
        self._refuse(
            entry.name,
            ActivationRefusal.NOT_APPROVED,
            f"no human has approved {entry.name!r} on the board: {detail}",
        )

    @staticmethod
    def _is_activation_question(question: Question, name: str) -> bool:
        """Whether ``question`` is this gateway's approval question for ``name``."""
        return (
            question.context.get("kind") == ACTIVATION_QUESTION_KIND
            and question.context.get("skill") == name
        )

    # ── refusing, and saying so ─────────────────────────────────────

    def _refuse(self, name: str, reason: ActivationRefusal, message: str) -> NoReturn:
        """Journal the refusal and raise it; the candidate stays in quarantine."""
        self._journal(
            SKILL_ACTIVATION_REFUSED_KIND,
            {"skill": name, "reason": reason.value, "detail": message},
        )
        refused = plugin_symbol("skills_memory.errors", "SkillActivationRefusedError")
        raise refused(message, skill=name, reason=reason)

    def _journal(self, kind: str, payload: dict[str, object]) -> None:
        """Record one gateway event, best-effort like every journal producer."""
        from src.tracing import emit_op_event

        try:
            emit_op_event(
                kind,
                "info",
                kind,
                payload,
                project_path=self._project_path,
                elements=["COM-052"],
                element_id="COM-052",
                delivery=True,
                operation=kind,
                outcome="ok",
            )
        except Exception:
            logger.warning(
                "Could not journal %s for skill %r.",
                kind,
                payload.get("skill"),
                exc_info=True,
            )

    @staticmethod
    def _question_text(entry: Any) -> str:
        """The board question's own text: the scan results, in one message."""
        findings = (
            "\n".join(f"- {finding.describe()}" for finding in entry.findings)
            or "- none"
        )
        return (
            f"Activate the external skill {entry.name!r}?\n"
            f"Source: {entry.source}\n"
            f"Scan verdict: {entry.verdict.value} (scanned "
            f"{entry.scanned_at.isoformat()})\n"
            f"Content hash: {entry.content_hash}\n"
            f"Findings:\n{findings}\n"
            f"Answer {APPROVE_ANSWER!r} to activate it, {REJECT_ANSWER!r} to "
            "keep it in quarantine."
        )
