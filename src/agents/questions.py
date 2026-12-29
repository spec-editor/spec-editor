"""Async question list from agents to the human.

Agents ask questions via request_clarification, without blocking work.
The human answers via answer_question. The orchestrator tracks.

Id allocation and persistence are delegated to
:class:`src.agents.question_ids.QuestionStore`, which allocates every id from a
single persistent counter incremented under the same lock as the append —
not from this file's line count or from how many questions are open — and
independently re-checks for a duplicate id before writing (REQ-032), so
listing and per-id lookup always agree on exactly one row per id (REQ-033).

Every question is classified into exactly one category before it can ever
reach the human (REQ-026): ``product`` (a end-user scenario, functionality,
priority, user risk, or an ambiguity in the requirement itself) or
``technical`` (environment/tooling, provider limits/failures, something
that cannot be checked statically, an agent failure, internal ids/gates).
The category is assigned once, at creation, and only ever read afterwards
(REQ-026) -- :func:`default_stale_reason`'s queue-hygiene sweep never
re-derives it from the question's text, and never closes a question on
the basis of its category or of an element id merely appearing in its
text (REQ-030): a question is only ever auto-closed once its subject
itself is confirmed gone.











"""

import json
import re
import time
from collections.abc import Callable, Collection
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from src.agents.question_ids import QuestionStore
from src.tracing import implements, implements_module

implements_module(
    "REQ-026",
    "REQ-030",
    "REQ-031",
    "REQ-032",
    "REQ-033",
    "REQ-060",
    "REQ-061",
    "REQ-071",
    "COM-885",
    "COM-1011",
)


#: Vocabulary that marks a question as ``technical`` (REQ-026): environment
#: and tooling, provider limits/failures, static-check impossibility, agent
#: failure, internal identifiers and gates. Matched case-insensitively
#: against the raw question text.
_TECHNICAL_HINTS_RE = re.compile(
    r"""\b(
        provider | timeout | rate.?limit | environment | \benv\b | stand |
        gate | agent[:\s] | remedy | infrastructure | traceback |
        stack.?trace | unverifiable | risk\s+[A-D]\b | contributing\s+factors |
        degraded | retry | escalat\w* | composed\s+agent
    )\b""",
    re.IGNORECASE | re.VERBOSE,
)

#: A spec/internal element id (``REQ-026``, ``AC-1``, ``WID-019``,
#: ``SRC-BUG-068`` ...) — its mere presence in a question also marks it
#: ``technical``, since a product-language question never names one
#: (REQ-026).
_ELEMENT_ID_RE = re.compile(r"\b[A-Z]{2,}(?:-[A-Z0-9]+)+-\d+\b|\bAC-\d+\b")

#: Whitespace/case-insensitive normalisation for de-duplicating questions
#: (REQ-030): two questions about the same source that only differ in
#: whitespace or case are the same question.
_WHITESPACE_RE = re.compile(r"\s+")


#: A remedy/environment failure whose wording names the past attempt rather
#: than a standing product decision -- REQ-030's own example
#: ("remedy failed: Failed to change directory"). A question still phrased
#: this way is about a run that already happened, not one a human can act
#: on now.
_STALE_REMEDY_RE = re.compile(r"\bremedy\s+failed\b", re.IGNORECASE)

#: Context ``kind`` of a question about a missing or stuck plan of its
#: named elements: closed once every one of them has a live current plan
#: (REQ-030).
PLAN_QUESTION_KINDS = frozenset({"missing_plan", "stuck_plan"})

#: Context ``kind`` of a question about a duplicate file of its named
#: elements: closed once none of them is backed by two files (REQ-030).
DUPLICATE_FILE_KIND = "duplicate_element_file"


#: ``context["origin"]`` of a question raised by a HOST onboarding failure
#: (REQ-258): it closes only on a human answer or a later passed round.
ONBOARDING_ORIGIN = "host_onboarding"


@implements(
    "REQ-030",
    "REQ-447",
    "REQ-258",
    "COM-2892",
    note="a plan superseded with superseded_by null is; an onboarding failure question is exempt here",
)
def default_stale_reason(
    question: "Question",
    *,
    element_exists: "Callable[[str], bool] | None" = None,
    blocked_elements: "Collection[str] | None" = None,
    plan_superseded: "Callable[[str], bool] | None" = None,
    element_confirmed: "Callable[[str], bool] | None" = None,
    has_live_plan: "Callable[[str], bool] | None" = None,
    has_duplicate_file: "Callable[[str], bool] | None" = None,
) -> str | None:
    """Why ``question`` should be auto-closed as ``obsolete``, or ``None``
    if it is still live (REQ-030).

    Closure depends ONLY on whether the question's subject still exists,
    never on its category or on the mere presence of an element id in its
    text (REQ-030: neither is a valid closure reason -- SRC-BUG-173 found
    every analysis escalation naming a live source closed as ``technical``
    within minutes of being asked, hiding it from the owner). A question
    whose text is itself the record of a past failed remedy attempt
    (:data:`_STALE_REMEDY_RE`) is stale because the environment failure it
    names is already over. A question naming an element id (its
    context ``element_ids`` -- never its text or ``source``, COM-885) is stale only when ``element_exists``
    confirms every named id is gone; with no id named, or no
    ``element_exists`` check available, it is left open. A question of a
    :data:`PLAN_QUESTION_KINDS` kind is stale once every named element has
    a live current plan; one of :data:`DUPLICATE_FILE_KIND` once no named
    element is backed by a duplicate file any more.


    """
    named = set(question.context.get("element_ids") or [])
    untested = set(question.context.get("untested_element_ids") or [])
    if question.context.get("element_id"):
        named.add(str(question.context["element_id"]))
    named |= untested
    kind = question.context.get("kind")
    if blocked_elements is not None and named & set(blocked_elements):
        return None  # REQ-071: still blocked by this escalation
    if _STALE_REMEDY_RE.search(question.question or ""):
        return "refers to a past remedy attempt, not a current decision (REQ-030)"
    if element_exists is not None:
        if named and not any(element_exists(eid) for eid in named):
            return "named element no longer exists (REQ-030)"
    if (
        untested
        and element_confirmed is not None
        and any(not element_confirmed(eid) for eid in untested)
    ):
        return None  # COM-2892: untested element remains reviewed/unconfirmed
    plan_id = question.context.get("plan_id")
    if plan_id and plan_superseded is not None and plan_superseded(str(plan_id)):
        # no newer plan: a question about an element with no live plan stays open
        if not named or (
            has_live_plan is not None and all(has_live_plan(eid) for eid in named)
        ):
            return "plan superseded by a newer plan (REQ-030)"
    if (
        named
        and element_confirmed is not None
        and question.context.get("origin") != ONBOARDING_ORIGIN
    ):
        if all(element_confirmed(eid) for eid in named):
            return "named element is confirmed (REQ-030)"
    if named and kind in PLAN_QUESTION_KINDS and has_live_plan is not None:
        if all(has_live_plan(eid) for eid in named):
            return "named element has a live current plan (REQ-030)"
    if named and kind == DUPLICATE_FILE_KIND and has_duplicate_file is not None:
        if not any(has_duplicate_file(eid) for eid in named):
            return "duplicate element file is gone (REQ-030)"
    return None


def classify_category(question: str) -> str:
    """``"product"`` or ``"technical"`` for ``question``'s raw text (REQ-026).

    ``technical`` for anything naming an internal element id or matching
    :data:`_TECHNICAL_HINTS_RE` (environment/provider/gate/internal
    vocabulary); ``product`` otherwise -- the safe default for a genuine
    end-user question, which must never be blocked from reaching a human.
    """
    text = question or ""
    if _ELEMENT_ID_RE.search(text) or _TECHNICAL_HINTS_RE.search(text):
        return "technical"
    return "product"


def normalize_question_text(question: str) -> str:
    """Case/whitespace-normalised form of ``question``, for de-duplication
    (REQ-030)."""
    return _WHITESPACE_RE.sub(" ", (question or "").strip().lower())


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _parse_iso(value: str) -> datetime | None:
    """``value`` as an aware datetime (naive ones read as UTC), or ``None``."""
    try:
        parsed = datetime.fromisoformat((value or "").strip())
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


@implements("COM-180")
class Question(BaseModel):
    """Question from an agent."""

    id: str = ""
    agent: str = ""
    question: str = ""
    options: list[str] = Field(default_factory=list)  # answer choices
    status: str = "open"  # open, parked, answered, consumed, dismissed, obsolete
    answer: str = ""
    timestamp: str = ""
    #: ``"product"`` or ``"technical"`` (REQ-026) -- assigned by
    #: :meth:`QuestionList.ask` before the question is ever stored, never
    #: left unset.
    category: str = "product"
    #: The source/element this question is about, used to de-duplicate
    #: (REQ-030) and to cap technical escalations per source (REQ-027).
    #: Defaults to ``agent`` when the caller names none.
    source: str = ""
    #: Caller-owned payload carried alongside the question and still
    #: readable once it is answered -- e.g. COM-180's saved reference to
    #: the AnalysisDoc a cross-validation question is about, so the answer
    #: can act on that same document instead of triggering a fresh one.
    #: ``answer()`` never touches this: only the status/answer fields are
    #: updated, so a caller's context survives being answered.
    #:
    #:
    context: dict[str, Any] = Field(default_factory=dict)
    #: ISO time the question left ``open`` (answered, auto-resolved or
    #: closed as obsolete); empty while open and on rows written before the
    #: stamp existed. ``consumed`` keeps the stamp of the answer. The
    #: owner's feed (:meth:`QuestionList.feed`) selects recently answered
    #: questions by it.
    answered_at: str = ""
    #: ``"owner"`` or ``"team"`` -- whom the question is addressed to. Set
    #: once where the question is created, only read afterwards (COM-1011).
    audience: str = "team"
    #: The rule that raised the question and why the agent could not decide
    #: it itself (the autonomy boundary); shown on the inbox card (REQ-062).
    rule: str = ""
    boundary: str = ""


#: A team question unanswered this long becomes an operator incident
#: (COM-1862); its audience never changes to owner.
TEAM_ESCALATION_WINDOW = timedelta(hours=4)


@implements("COM-1829")
def is_delivered_plan_notice(question: str, context: dict[str, Any] | None) -> bool:
    """A notice that a source has a delivered plan: context kind
    ``delivered_plan`` or the ``no re-analysis needed`` text of
    MOD-011.check_reanalysis.


    """
    if (context or {}).get("kind") == "delivered_plan":
        return True
    text = question.lower()
    return "no re-analysis needed" in text or "has delivered plan" in text


#: Answer that records a standing decision for the question's rule+source
#: (REQ-062): the same rule then raises no question for that case.
ALWAYS_FOR_THIS_CASE = "always for this case"


class QuestionWithoutOptionsError(ValueError):
    """Typed refusal of a question whose options list is empty (MOD-002)."""


@implements("REQ-062", "REQ-031", "REQ-032", "REQ-033")
class QuestionList:
    """List of questions in the questions.jsonl file."""

    def __init__(self, project_path: Path) -> None:
        self._store = QuestionStore(project_path)

    @implements(
        "COM-1011",
        "COM-1862",
        "COM-1139",
        "COM-1829",
        "COM-1150",
        "COM-2435",
        note="a technical question is never an owner question.; no exception -- nothing is stored, nothing reaches the inbox.; a delivered-plan notice is a log record.; a duplicate stores nothing, the open id is returned and journalled.; at most one open question per source and; the Inbox entry stays; the chat push is extra.",
    )
    def ask(
        self,
        agent: str,
        question: str,
        options: list[str] | None = None,
        *,
        context: dict[str, Any] | None = None,
        category: str | None = None,
        source: str | None = None,
        audience: str,
        rule: str = "",
        boundary: str = "",
    ) -> Question:
        """Ask a question. ``audience`` (``owner``/``team``) is stored once
        on the new row (COM-1011); any other value raises ``ValueError``.
        Returns the created Question. ``audience`` is required: every creation
        path passes it explicitly, no default decides it.



        Every question is classified ``product``/``technical`` before it
        can be stored (REQ-026 -- :func:`classify_category` when
        ``category`` is not given explicitly), and the classification is
        recorded on the stored row either way. This method itself does not
        refuse a ``technical`` classification -- it is the low-level append
        used by internal/manager-facing questions (e.g. gate questions) that
        legitimately carry an element id -- :meth:`ask_product_question` is
        the entrypoint that enforces REQ-026 end to end for anything meant
        to reach a human: it classifies first and creates nothing when the
        result is ``technical``.

        A duplicate of an OPEN question -- same source, text and audience,
        or same text and same non-empty context ``element_ids`` set -- stores
        nothing: the open question is returned and
        ``question/duplicate-suppressed`` is journalled with
        ``open_question_id`` (COM-1150).

        Before creating anything, an existing OPEN question with the same
        ``category``/``source``/normalised text is looked up and updated
        (timestamp, options, context) instead of adding a duplicate (REQ-030) -- ``source`` defaults
        to ``agent`` when not given.
        """
        if audience not in ("owner", "team"):
            raise ValueError(f"audience must be 'owner' or 'team', got {audience!r}")
        resolved_category = category or classify_category(question)
        if resolved_category == "technical":
            audience = "team"
        resolved_source = source or agent
        normalized = normalize_question_text(question)
        if rule and ALWAYS_FOR_THIS_CASE not in (options or []):
            # REQ-062: the card always offers «always for this case».
            options = [*(options or []), ALWAYS_FOR_THIS_CASE]
        if not options:
            raise QuestionWithoutOptionsError(
                f"question from {agent!r} has an empty options list and is refused"
            )

        if is_delivered_plan_notice(question, context):
            return self._log_notice(
                agent,
                question,
                options,
                context,
                resolved_category,
                resolved_source,
                audience,
            )

        standing = self._standing_answer(rule, resolved_source) if rule else None
        if standing is not None:
            # A standing decision covers this case: nothing is stored.
            return Question(
                agent=agent,
                question=question,
                options=options or [],
                status="answered",
                answer=standing,
                timestamp=_now_iso(),
                answered_at=_now_iso(),
                category=resolved_category,
                source=resolved_source,
                audience=audience,
                rule=rule,
                boundary=boundary,
            )

        element_set = set((context or {}).get("element_ids") or [])
        for existing in self.list_open():
            same_source = (
                existing.source == resolved_source
                and existing.question == question
                and existing.audience == audience
            )
            same_elements = (
                bool(element_set)
                and existing.question == question
                and set(existing.context.get("element_ids") or []) == element_set
            )
            if same_source or same_elements:
                self._journal_duplicate(existing, agent, sorted(element_set))
                return existing
        kind = (context or {}).get("kind")
        if source and kind:
            # kind -- a repeat replaces the open one in place.
            for existing in self.list_open():
                if existing.source == source and existing.context.get("kind") == kind:
                    # COM-2164: while the cause is unchanged the repeat keeps the duty
                    # proposal and its reported flags, so the duty agent is not asked again.
                    kept = (
                        {
                            k: existing.context[k]
                            for k in (
                                "proposal",
                                "note",
                                "unappliable_reported",
                                "unappliable_class",
                                "unappliable_subject",
                                "unappliable_reason",
                                "unappliable_policy_fingerprint",
                            )
                            if k in existing.context
                        }
                        if (context or {}).get("cause") == existing.context.get("cause")
                        else {}
                    )
                    replaced = self._store.update(
                        existing.id,
                        question=question,
                        options=options,
                        context={**kept, **(context or {})},
                        timestamp=_now_iso(),
                    )
                    return Question(**replaced) if replaced else existing
        for existing in self.list_open():
            if (
                existing.category == resolved_category
                and existing.source == resolved_source
                and normalize_question_text(existing.question) == normalized
            ):
                refreshed = self._store.update(
                    existing.id,
                    timestamp=datetime.now(UTC).isoformat(),
                    options=options or existing.options,
                    context={**existing.context, **(context or {})},
                )
                return Question(**refreshed) if refreshed else existing

        q = Question(
            agent=agent,
            question=question,
            options=options or [],
            status="open",
            timestamp=datetime.now(UTC).isoformat(),
            context=context or {},
            category=resolved_category,
            source=resolved_source,
            audience=audience,
            rule=rule,
            boundary=boundary,
        )
        record = self._store.allocate_and_append(q.model_dump())
        self._journal_lifecycle("asked", record)
        created = Question(**record)
        if created.audience == "owner":
            from src.channels.owner_push import push_owner_question

            push_owner_question(self._store.project_path, created)
        return created

    @implements("COM-2198")
    def _journal_lifecycle(self, action: str, record: dict[str, Any]) -> None:
        """Journal question lifetimes for the duty window."""
        from src.tracing import emit_op_event

        emit_op_event(
            f"question/{action}",
            "info",
            f"question/{action}",
            {"question_id": record["id"], "audience": record.get("audience")},
            project_path=self._store.project_path,
            element_id="COM-2198",
            operation="question_lifecycle",
            delivery=True,
            outcome="ok",
        )

    @implements("COM-1150")
    def _journal_duplicate(
        self, existing: Question, agent: str, element_ids: list[str]
    ) -> None:
        """Best-effort ``question/duplicate-suppressed`` entry for a refused
        duplicate ask; never raises.


        """
        from src.tracing import emit_op_event

        emit_op_event(
            "question/duplicate-suppressed",
            "info",
            "question/duplicate-suppressed",
            {
                "open_question_id": existing.id,
                "agent": agent,
                "source": existing.source,
                "element_ids": element_ids,
                "reason": "an open question with the same source exists",
            },
            project_path=str(self._store.project_path),
            elements=element_ids,
            element_id="COM-1150",
            operation="journal_duplicate",
            delivery=True,
            outcome="empty",
        )

    @implements("COM-1829")
    def _log_notice(
        self,
        agent: str,
        question: str,
        options: list[str],
        context: dict[str, Any] | None,
        category: str,
        source: str,
        audience: str,
    ) -> Question:
        """Journal ``question/notice-logged`` instead of storing a question;
        the returned row is never persisted.


        """
        from src.tracing import emit_op_event

        element_ids = list((context or {}).get("element_ids") or [])
        emit_op_event(
            "question/notice-logged",
            "info",
            "question/notice-logged",
            {
                "agent": agent,
                "source": source,
                "text": question,
                "context": context or {},
            },
            project_path=str(self._store.project_path),
            elements=element_ids,
            element_id="COM-1829",
            operation="log_notice",
            delivery=True,
            outcome="ok",
        )
        now = _now_iso()
        return Question(
            agent=agent,
            question=question,
            options=options,
            status="dismissed",
            timestamp=now,
            answered_at=now,
            context=context or {},
            category=category,
            source=source,
            audience=audience,
        )

    @implements("COM-1862")
    def escalate_unanswered_team(self, now: datetime | None = None) -> list[str]:
        """Journal one operator incident (``delivery/incident``) for every
        open team question unanswered for :data:`TEAM_ESCALATION_WINDOW`;
        the question keeps audience ``team`` and no owner question is asked.
        Each question raises its incident once (``incident_at`` in its
        context). Returns the ids of the questions escalated now.


        """
        from src.tracing import emit_op_event

        moment = now or datetime.now(UTC)
        escalated: list[str] = []
        for q in self.list_open():
            if q.audience != "team" or q.context.get("incident_at"):
                continue
            asked = _parse_iso(q.timestamp)
            if asked is None or moment - asked < TEAM_ESCALATION_WINDOW:
                continue
            emit_op_event(
                "delivery/incident",
                "info",
                "delivery/incident",
                {
                    "source": "duty",
                    "question_id": q.id,
                    "kind": q.context.get("kind", ""),
                    "summary": f"team question {q.id} unanswered for {TEAM_ESCALATION_WINDOW}: {q.question.splitlines()[0] if q.question else ''}",
                },
                project_path=str(self._store.project_path),
                element_id="COM-1862",
                operation="escalate_unanswered_team",
                delivery=True,
                outcome="ok",
            )
            self._store.update(
                q.id, context={**q.context, "incident_at": moment.isoformat()}
            )
            escalated.append(q.id)
        return escalated

    @implements("COM-2001")
    def migrate_stored_audience(self, *, dry_run: bool = False) -> list[str]:
        """One-off: set audience ``team`` on every stored open question whose
        category is ``technical``, whose text starts with a ``[team:…]`` tag
        or whose context ``routing_tags`` name ``team`` or a ``team:…`` route, whatever
        audience was stored. A ``product`` question without such a tag keeps
        its audience. Journals ``question/migrated`` with the corrected ids
        and returns them; a second run finds nothing and changes nothing.
        With ``dry_run=True``, returns the ids to correct without writing
        questions or journalling anything.


        """
        from src.tracing import emit_op_event

        changed: list[str] = []
        # Inspect persisted values: a model default of team must not hide a
        # missing audience on a stored row from this explicit migration.
        for row in self._store.list_all():
            if row.get("status") != "open" or row.get("audience") == "team":
                continue
            tags = (row.get("context") or {}).get("routing_tags")
            routed = isinstance(tags, list) and any(
                isinstance(t, str) and (t == "team" or t.startswith("team:"))
                for t in tags
            )
            if not (
                row.get("category") == "technical"
                or (row.get("question") or "").lstrip().startswith("[team:")
                or routed
            ):
                continue
            if dry_run or self._store.update(row["id"], audience="team"):
                changed.append(row["id"])
        if changed and not dry_run:
            emit_op_event(
                "question/migrated",
                "info",
                "question/migrated",
                {"migration": "stored_audience", "questions": changed},
                project_path=str(self._store.project_path),
                element_id="COM-2001",
                operation="migrate_stored_audience",
                delivery=True,
                outcome="ok",
            )
        return changed

    @implements("COM-904")
    def refresh_open(
        self,
        question_id: str,
        question: str,
        options: list[str],
        context: dict[str, Any],
    ) -> Question | None:
        """Rewrite an OPEN question in place (text, options, context, time).

        ``None`` when the question is not open any more.


        """
        existing = self._store.get(question_id)
        if existing is None or existing.get("status") != "open":
            return None
        refreshed = self._store.update(
            question_id,
            question=question,
            options=options,
            context=context,
            timestamp=_now_iso(),
        )
        return Question(**refreshed) if refreshed else None

    def ask_product_question(
        self,
        agent: str,
        question: str,
        options: list[str] | None = None,
        *,
        context: dict[str, Any] | None = None,
        source: str | None = None,
    ) -> "Question | None":
        """Ask a HUMAN-facing question, enforcing REQ-026 end to end.

        Unlike :meth:`ask` (which stores whatever category it classifies,
        for backward-compatible callers that already curate their own
        text), this is the entrypoint for a caller that means to put a
        question in front of a human: it classifies ``question``, and
        returns ``None`` without creating anything when it comes out
        ``technical`` -- exactly the case REQ-026 forbids escalating.
        Duplicate suppression (REQ-030) applies exactly as in :meth:`ask`.
        """
        if classify_category(question) == "technical":
            return None
        return self.ask(
            agent,
            question,
            options,
            context=context,
            category="product",
            source=source,
            audience="owner",
        )

    @implements("CON-083")
    def ask_acceptance_failure(
        self,
        agent: str,
        element_id: str,
        plan_id: str,
        failing_criteria: list[str],
        rounds: int,
        options: list[str] | None = None,
    ) -> Question:
        """Raise a delivery question for an element whose acceptance keeps
        failing: a short human title (``CON-071: acceptance keeps failing
        after 4 rounds — AC-10``, no routing tag, no plan id) and the
        structured findings (element, plan, failing criteria, rounds) are
        stored in ``context`` at creation.


        """
        context = acceptance_failure_context(
            [element_id], plan_id, failing_criteria, rounds
        )
        title = context["title"]
        return self.ask(
            agent,
            title,
            options or ["Fix the criteria", "Fix the code", "Drop the criteria"],
            context=context,
            category="technical",
            source=element_id,
            audience="team",
        )

    @implements("COM-2277", note="MOD-011.report_stale_criterion")
    def ask_stale_criterion(
        self,
        agent: str,
        element_id: str,
        criterion_id: str,
        plan_id: str,
    ) -> Question:
        """Raise one question naming a criterion whose test was removed in the
        same plan (verify said ``No tests found``); it is a stale criterion,
        not a code failure, so the caller does not retry it.


        """
        title = (
            f"{element_id}: criterion {criterion_id} is stale — "
            f"its test was removed in plan {plan_id}"
        )
        return self.ask(
            agent,
            title,
            ["Retire the criterion", "Rewrite the criterion", "Restore the test"],
            context={
                "title": title,
                "element_id": element_id,
                "plan_id": plan_id,
                "stale_criterion": criterion_id,
            },
            category="technical",
            source=element_id,
            audience="team",
        )

    def close_obsolete(self, question_id: str, reason: str) -> "Question | None":
        """Close an open question as ``obsolete`` with ``reason`` (REQ-030).

        Used for a question whose requirement/criterion changed or was
        dropped, or whose blocking environment error no longer reproduces
        -- never for one a human is still expected to weigh in on.

        Leaving the queue this way requeues the question's source (REQ-061)
        exactly like :meth:`answer` does.
        """
        existing = self._store.get(question_id)
        if existing is None or existing.get("status") != "open":
            return None
        updated = self._store.update(
            question_id, status="obsolete", answer=reason, answered_at=_now_iso()
        )
        if updated:
            self._journal_lifecycle("closed", updated)
            self._requeue_source(Question(**updated))
        return Question(**updated) if updated else None

    @implements("COM-2039")
    def park(self, question_ids: Collection[str]) -> list[str]:
        """open -> parked for every id, in one locked rewrite. A parked
        question is no longer ``open``, so the duty pass, the analysts and
        the hourly validation skip it (COM-2039, COM-1975).


        """
        rows = self._store.list_all()
        wanted = set(question_ids)
        ids = [
            r["id"] for r in rows if r.get("id") in wanted and r.get("status") == "open"
        ]
        self._store.update_many({i: {"status": "parked"} for i in ids})
        for question_id in ids:
            self._journal_lifecycle("closed", {"id": question_id})
        return ids

    @implements("COM-2039")
    def update_many(self, updates: dict[str, dict[str, Any]]) -> list[Question]:
        """Apply ``{id: fields}`` to many questions with a single rewrite."""
        return [Question(**row) for row in self._store.update_many(updates).values()]

    def sweep_obsolete(self, is_stale) -> list["Question"]:
        """Close every open question ``is_stale(question) -> str | None``
        names as stale, with the returned string as its close reason
        (REQ-030). Runs at the start of a cycle so agents reassess the
        queue rather than wait for a human to notice it went stale."""
        closed: list[Question] = []
        for q in self.list_open():
            reason = is_stale(q)
            if reason:
                updated = self.close_obsolete(q.id, reason)
                if updated is not None:
                    closed.append(updated)
        return closed

    @implements("COM-2258", "REQ-030")
    def sweep_obsolete_incremental(
        self,
        is_stale: Callable[[Question], str | None],
        *,
        subject_version: Callable[[dict[str, Any]], Any],
        checked: dict[str, Any],
        cursor: str | None,
        deadline: float,
    ) -> str | None:
        """Check changed open rows, returning the next id when time runs out.

        Raw rows come from the store cache; unchanged questions are never
        materialised or passed to the closure predicate. Save a version only
        after evaluation and closure succeed, so failures can be retried.



        """
        rows = self._store.open_rows()
        start = next((i for i, row in enumerate(rows) if row["id"] == cursor), 0)
        for row in rows[start:]:
            if time.monotonic() >= deadline:
                return row["id"]
            question_id = row["id"]
            version = (
                json.dumps(row, sort_keys=True),
                subject_version(row.get("context") or {}),
            )
            if checked.get(question_id) == version:
                continue
            if time.monotonic() >= deadline:
                return question_id
            reason = is_stale(Question(**row))
            if reason:
                self.close_obsolete(question_id, reason)
            checked[question_id] = version
        open_ids = {row["id"] for row in rows}
        for question_id in checked.keys() - open_ids:
            del checked[question_id]
        return None

    @implements("COM-180")
    def get(self, question_id: str) -> Question | None:
        """The one question with this id, or ``None`` -- whatever its status."""
        record = self._store.get(question_id)
        return Question(**record) if record else None

    @implements("COM-2218")
    def history(self) -> list[Question]:
        """Every question ever asked, archived ones included."""
        return [Question(**row) for row in self._store.list_history()]

    @implements("COM-1413")
    def get_by_gate_id(self, gate_id: str) -> Question | None:
        """The one question raised for ``gate_id`` (``[gate:<kind>:<gate_id>]``),
        whatever its status, or ``None``.


        """
        suffix = f":{gate_id}]"
        for q in self._all():
            text = q.question or ""
            if text.startswith("[gate:") and text.split(" ", 1)[0].endswith(suffix):
                return q
        return None

    @implements("REQ-035")
    def list_open(self) -> list[Question]:
        """List of open questions.

        REQ-035: the inbox (and any other caller of this method, e.g.
        ``list_questions_tool``) never shows a gatekeeper question whose
        gate has already been decided — a gate decision closes its linked
        question (REQ-034, :meth:`~gates.service.GateService.decide`),
        so it no longer has ``status == "open"`` and is filtered out here
        like any other answered question.


        """
        return self._filter(status="open")

    @implements("COM-885", "COM-1551")
    def list_open_about(self, element_id: str) -> list[Question]:
        """Open questions whose context ``element_ids`` contain ``element_id``.

        The single definition of an element waiting for a human: only
        ``status == "open"`` and the context ``element_ids`` list count --
        question text, ``source`` and ``delivery_state`` are never read.

        Served from the store's open-question index; models are built only
        for the open questions about this element.



        """
        return [Question(**row) for row in self._store.open_rows_about(element_id)]

    @implements("COM-885", "COM-1551")
    def has_open_question(self, element_id: str) -> bool:
        """True exactly when an open question lists ``element_id`` -- an
        index lookup that builds no model.



        """
        return bool(self._store.open_rows_about(element_id))

    @implements("COM-052")
    def list_answered(self) -> list[Question]:
        """Answered questions, in the order they were asked.

        The inbox only ever needs the open ones, but a caller acting on a
        human's decision needs the answers themselves — COM-052's activation
        gateway (:class:`~src.delegation.skill_activation.SkillActivationGate`)
        reads them to find the approval a quarantined skill was given, which
        must come off the board rather than from whoever asks to activate.


        """
        return self._filter(status="answered")

    @implements("COM-506")
    def mark_consumed(self, question_id: str) -> Question | None:
        """answered -> consumed: the answer was acted on, exactly once."""
        existing = self._store.get(question_id)
        if existing is None or existing.get("status") != "answered":
            return None
        updated = self._store.update(question_id, status="consumed")
        return Question(**updated) if updated else None

    @implements(
        "COM-1850",
        "COM-2199",
        note="the answering actor travels with the answer.; only a human intervention can be missed.",
    )
    def answer(
        self, question_id: str, answer: str, actor: str = "operator"
    ) -> Question | None:
        """Answer a question. Returns the updated Question or None.

        Answering takes the question out of the queue, which requeues its
        source (REQ-061) so work on it resumes instead of staying stopped
        where the question left it.
        """
        existing = self._store.get(question_id)
        if existing is None or existing.get("status") != "open":
            return None

        updated = self._store.update(
            question_id,
            status="answered",
            answer=answer,
            answered_at=_now_iso(),
            context={**(existing.get("context") or {}), "answered_by": actor},
        )
        if updated and answer.strip().lower() == ALWAYS_FOR_THIS_CASE:
            self._record_standing(Question(**updated), actor)
        if updated:
            self._journal_lifecycle("answered", updated)
            if updated.get("audience") == "team":
                from src.agents.operator_on_duty import journal_subject_intervention

                journal_subject_intervention(
                    self,
                    question_id,
                    str(existing.get("question") or ""),
                    answer,
                    "question_answer",
                    actor=actor,
                )
            self._requeue_source(Question(**updated))
            self._apply_gate_answer(Question(**updated), actor)
        return Question(**updated) if updated else None

    @property
    def _standing_path(self) -> Path:
        return self._store.project_path / "standing_decisions.jsonl"

    def _standing_rows(self) -> list[dict[str, Any]]:
        if not self._standing_path.exists():
            return []
        return [
            json.loads(line)
            for line in self._standing_path.read_text().splitlines()
            if line.strip()
        ]

    def _standing_answer(self, rule: str, source: str) -> str | None:
        for row in self._standing_rows():
            # A class-level standing answer (source "*") costs no model call.
            if row["rule"] == rule and row["source"] in (source, "*"):
                return row["answer"]
        return None

    def _record_standing(self, question: "Question", actor: str) -> None:
        """REQ-062: «always for this case» stores a standing decision."""
        if not question.rule:
            return
        row = {
            "rule": question.rule,
            "source": question.source,
            "answer": ALWAYS_FOR_THIS_CASE,
            "question_id": question.id,
            "actor": actor,
            "at": _now_iso(),
        }
        with self._standing_path.open("a") as fh:
            fh.write(json.dumps(row) + "\n")

    @implements("COM-1413", note="the applied answer is acted on once.")
    def _apply_gate_answer(self, question: "Question", actor: str) -> None:
        """COM-721 / COM-980: an answer to a ``[gate:...]`` or ``[source:...]``
        question decides its target in the same operation. Does nothing without
        the delivery plugin."""
        if not (question.question or "").startswith(("[gate:", "[source:")):
            return
        from src.extensions.registry import get_extension

        applied = get_extension("delivery").apply_gate_answer(
            self._store.project_path, question=question, actor=actor
        )
        if applied is not None:
            self.mark_consumed(question.id)

    def _requeue_source(self, question: "Question") -> None:
        """REQ-061: put ``question``'s source back to work now it has left
        the queue. Imported lazily to avoid a cycle with
        the delivery plugin's question routing, which itself depends
        on this module's :class:`Question`. Without the delivery plugin there
        is no queue to put the source back on and this does nothing."""
        from src.extensions.registry import get_extension

        get_extension("delivery").requeue_question_source(
            self._store.project_path, question=question
        )

    @implements("COM-495")
    def resolve_analysis_questions(
        self, source_id: str, *, note: str
    ) -> list[Question]:
        """Close every open ``[team:analysis]`` question tagged with
        ``source_id`` as ``answered``, with ``note`` as the answer text and
        ``context["auto_resolved"] = True`` marking the closure as not a
        human answer.

        Deterministic, idempotent (only ``open`` questions are touched, so a
        repeat call is a no-op), and never fires E10 (:meth:`~pipeline.
        engine.DeliveryEngine._rule_e10` skips a question whose
        context carries ``auto_resolved``).


        """
        needle_a = f"[team:analysis][{source_id}]"
        needle_b = f"[team:analysis][{source_id},"
        resolved: list[Question] = []
        for question in self._filter(status="open"):
            text = question.question or ""
            if not (text.startswith(needle_a) or text.startswith(needle_b)):
                continue
            updated = self._store.update(
                question.id,
                status="answered",
                answer=note,
                answered_at=_now_iso(),
                context={**question.context, "auto_resolved": True},
            )
            if updated:
                resolved.append(Question(**updated))
        return resolved

    @implements("COM-181")
    def update_context(self, question_id: str, **context: Any) -> Question | None:
        """Merge ``context`` into a question's own payload, status untouched.

        COM-181's cross-validation answer that matched none of the options
        is kept this way: the raw text and the parse error land in the
        question's context while it stays ``open``, because nobody has
        answered it yet.


        """
        existing = self._store.get(question_id)
        if existing is None:
            return None
        merged = {**(existing.get("context") or {}), **context}
        updated = self._store.update(question_id, context=merged)
        return Question(**updated) if updated else None

    @implements("COM-2127")
    def open_questions(self) -> list["Question"]:
        """The open questions from the store's open-row list, without a walk
        over every row (``query(status="open")`` minus the full scan).


        """
        return [Question(**row) for row in self._store.open_rows()]

    def query(
        self,
        *,
        status: str | None = None,
        category: str | None = None,
        source: str | None = None,
        agent: str | None = None,
    ) -> list["Question"]:
        """The single non-mutating retrieval path for questions (REQ-060).

        Every consumer -- the owner's UI inbox, operator tools, and
        agent-facing tools -- reads through this one method instead of each
        keeping its own filtering/serialisation, so the same filter
        parameters always yield the same set of questions regardless of who
        asks (REQ-060; SRC-BUG-173 found the plugin's ``list_questions`` and
        the UI inbox disagreeing because they were two separate
        implementations). It never writes: queue hygiene (closing stale
        questions) is a separate step, never folded into a read.

        ``status=None`` returns every question regardless of status;
        ``category``/``source``/``agent`` given as ``None`` are likewise
        not filtered on.
        """
        results = self._all()
        if status is not None:
            results = [q for q in results if q.status == status]
        if category is not None:
            results = [q for q in results if q.category == category]
        if source is not None:
            results = [q for q in results if q.source == source]
        if agent is not None:
            results = [q for q in results if q.agent == agent]
        return results

    @implements("COM-1012")
    def feed(self, answered_since: str) -> tuple[dict[str, int], list["Question"]]:
        """The owner's feed: ``(open_counts, items)`` in one read.

        ``open_counts`` counts the open questions per audience
        (``{"owner": n, "team": m}``, COM-1012).

        ``items`` are every open question plus every question that left
        ``open`` at or after ``answered_since`` (an ISO timestamp), in file
        order. A row written before ``answered_at`` existed is judged by its
        ``timestamp`` instead (when it was asked, so never later than its
        answer). An unparseable ``answered_since`` selects no closed
        question. Non-mutating, like :meth:`query`.


        """
        since = _parse_iso(answered_since)
        open_counts = {"owner": 0, "team": 0}
        items: list[Question] = []
        for q in self._all(dirty=True):  # dirty read: no store lock (COM-1012)
            if q.status == "open":
                open_counts[q.audience] = open_counts.get(q.audience, 0) + 1
                items.append(q)
                continue
            if since is None:
                continue
            closed_at = _parse_iso(q.answered_at or q.timestamp)
            if closed_at is not None and closed_at >= since:
                items.append(q)
        return open_counts, items

    def _filter(self, status: str) -> list[Question]:
        return [q for q in self._all() if q.status == status]

    def _all(self, *, dirty: bool = False) -> list[Question]:
        return [Question(**row) for row in self._store.list_all(dirty=dirty)]


@implements("CON-083", "CON-084", "COM-2686")
def acceptance_failure_context(
    element_ids: list[str],
    plan_id: str,
    failing_criteria: list[str],
    rounds: int,
) -> dict[str, Any]:
    """Short human title (no routing tag, no plan id) and structured
    findings of a delivery question about acceptance that keeps failing.



    """
    # COM-2686: a criterion is always carried whole as <element>#AC-<n>.
    bare = [c for c in failing_criteria if "#" not in c]
    if bare:
        raise ValueError(
            f"failing_criteria must be whole <element>#AC-<n> refs, got {bare}"
        )
    title = f"{', '.join(element_ids)}: acceptance keeps failing after {rounds} rounds"
    if failing_criteria:
        title += f" — {', '.join(failing_criteria)}"
    return {
        "title": title,
        "element_id": element_ids[0] if element_ids else None,
        "plan_id": plan_id,
        "failing_criteria": list(failing_criteria),
        "rounds": rounds,
        "routing_tags": ["team:delivery", *element_ids[:1]],
    }


def question_to_dict(q: "Question") -> dict[str, Any]:
    """The one serialisation of a :class:`Question` for a consumer-facing
    listing (REQ-060) -- always the id, full question text, and answer
    options, alongside the rest of the record.
    """
    return {
        "id": q.id,
        "agent": q.agent,
        "question": q.question,
        "options": q.options,
        "free_text_allowed": q.context.get("free_text_allowed") is True,
        "status": q.status,
        "answer": q.answer,
        "timestamp": q.timestamp,
        "category": q.category,
        "audience": q.audience,
        "rule": q.rule,
        "boundary": q.boundary,
    }


#: Cap of the one line a feed item carries instead of the full text.
SHORT_QUESTION_CHARS = 300


@implements("COM-2575", note="the row's element column reads the context's ids.")
def question_to_short_dict(q: "Question") -> dict[str, Any]:
    """A feed row: the first line of the question (at most
    :data:`SHORT_QUESTION_CHARS`), never the full text, the answer or the
    stored context -- those come from one ``get_question`` when the owner
    opens the row. ``truncated`` says the full text is longer than
    ``question``; ``title`` is set when the question carries its own
    one-line title (a refused-analysis question's ``refused_question``).
    """
    text = q.question or ""
    first = text.split("\n", 1)[0]
    if len(first) > SHORT_QUESTION_CHARS:
        first = first[: SHORT_QUESTION_CHARS - 1] + "…"
    row: dict[str, Any] = {
        "id": q.id,
        "agent": q.agent,
        "source": q.source,
        "question": first,
        "truncated": first != text,
        "options": q.options,
        "free_text_allowed": q.context.get("free_text_allowed") is True,
        "status": q.status,
        "timestamp": q.timestamp,
        "answered_at": q.answered_at,
        "category": q.category,
        "audience": q.audience,
        "rule": q.rule,
        "boundary": q.boundary,
    }
    proposal = (q.context or {}).get("proposal")
    if isinstance(proposal, dict):
        row["proposal"] = proposal
    refused = (q.context or {}).get("refused_question")
    if isinstance(refused, dict) and isinstance(refused.get("title"), str):
        row["title"] = refused["title"]
    elif isinstance((q.context or {}).get("title"), str):
        row["title"] = q.context["title"]
    tags = (q.context or {}).get("routing_tags")
    if isinstance(tags, list):
        row["tags"] = tags
    context_ids = (q.context or {}).get("element_ids")
    if isinstance(context_ids, list):
        row["element_ids"] = [i for i in context_ids if isinstance(i, str) and i]
    return row
