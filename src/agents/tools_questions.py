"""Agent tools for async questions (questions.jsonl)."""

from collections.abc import Callable
from pathlib import Path
from typing import Any

from src.providers.base import ToolDef
from src.providers.base import make_tool_params as _params
from src.tracing import implements, implements_module

implements_module("REQ-026", "REQ-030", "REQ-059", "COM-1579")


# ======================================================================
# Tool functions
# ======================================================================


@implements(
    "MOD-002", "COM-1139", note="the refusal of ``ask`` comes back as an error."
)
async def ask_question_tool(
    project_path: str,
    agent: str,
    question: str,
    options: list[str] | None = None,
) -> dict:
    """Ask an async question to the human/orchestrator. Does NOT block work.

    The question is written to questions.jsonl. You can continue working.
    The answer will come later — the orchestrator will deliver it in the next round.

    Args:
        project_path: path to project root
        agent: your name (Agent 1 / Agent 2)
        question: question text
        options: answer choices (required, non-empty)



    """
    from src.agents.questions import QuestionList, QuestionWithoutOptionsError

    ql = QuestionList(Path(project_path))
    try:
        q = ql.ask(agent=agent, question=question, options=options, audience="team")
    except QuestionWithoutOptionsError:
        return {
            "status": "error",
            "message": "options are required: pass a non-empty options list; nothing was stored",
        }
    return {
        "status": "ok",
        "question_id": q.id,
        "category": q.category,
        "message": f"Question {q.id} saved. Continue working, answer will arrive later.",
    }


UNMOVED_PLAN_OPTIONS = ["verify", "dispatch", "replan", "close"]


@implements("COM-1579", "COM-2892")
async def ask_unmoved_plan_options(
    project_path: str,
    plan_id: str,
    stall_class: str,
    retries: int = 2,
    agent: str = "engine",
    element_ids: list[str] | tuple[str, ...] | None = None,
    untested_element_ids: list[str] | tuple[str, ...] | None = None,
) -> dict:
    """Ask what to do with a plan that did not move after automatic retries.

    Offers verify, dispatch, replan and close; the text names the plan, the
    engine's diagnosed stall class and the retries made.


    """
    from src.agents.questions import QuestionList

    untested = [str(e) for e in (untested_element_ids or ()) if e]
    elements = [str(e) for e in (element_ids or ()) if e]
    for eid in untested:
        if eid not in elements:
            elements.append(eid)
    untested_note = f" Untested elements: {', '.join(untested)}." if untested else ""
    text = (
        f"Plan {plan_id} did not move after {retries} automatic retries. "
        f"Diagnosed stall class: {stall_class}. Choose a remedy.{untested_note}"
    )
    context: dict = {"plan_id": plan_id, "stall_class": stall_class, "retries": retries}
    if elements:
        context["element_ids"] = elements
    if untested:
        context["untested_element_ids"] = untested
    q = QuestionList(Path(project_path)).ask(
        agent=agent,
        question=text,
        options=list(UNMOVED_PLAN_OPTIONS),
        context=context,
        audience="owner",
    )
    return {
        "status": "ok",
        "question_id": q.id,
        "question": text,
        "options": list(UNMOVED_PLAN_OPTIONS),
    }


@implements("COM-1579")
def journal_stall_remedy(
    project_path: str, plan_id: str, stall_class: str, option: str
) -> None:
    """Journal the remedy the owner picked for an unmoved plan."""
    from src.tracing import emit_op_event

    emit_op_event(
        "plan/stall-remedy",
        "info",
        "plan/stall-remedy",
        {"plan_id": plan_id, "stall_class": stall_class, "option": option},
        project_path=project_path,
        element_id="COM-1579",
        operation="journal_stall_remedy",
        delivery=True,
        outcome="ok",
    )


@implements("REQ-059")
async def list_questions_tool(project_path: str, status: str = "open") -> dict:
    """Get the list of questions from questions.jsonl.

    Default — only open. status=all — all.

    Reads through :meth:`~src.agents.questions.QuestionList.query`, the
    single non-mutating retrieval path (REQ-060): listing never closes,
    reclassifies or otherwise rewrites a question (REQ-059). Queue hygiene
    (auto-closing stale questions, REQ-030) runs as a separate engine step
    (:meth:`~pipeline.engine.DeliveryEngine.
    _rule_question_hygiene`) at the start of a cycle, never inside this
    read path.


    """
    from src.agents.questions import QuestionList, question_to_dict

    ql = QuestionList(Path(project_path))
    questions = ql.query(status=None if status == "all" else "open")
    return {
        "count": len(questions),
        "questions": [question_to_dict(q) for q in questions],
    }


async def get_question_tool(project_path: str, question_id: str) -> dict:
    """One question in full, whatever its status: the full text, answer,
    options and the stored ``context`` the short rows of the owner's feed
    (``inbox`` with ``answered_since``) leave out -- read when the owner
    opens a row. Non-mutating (REQ-059).
    """
    from src.agents.questions import QuestionList, question_to_dict

    q = QuestionList(Path(project_path)).get(question_id)
    if q is None:
        return {"status": "error", "message": f"Question {question_id} not found"}
    return {
        "status": "ok",
        "question": {
            **question_to_dict(q),
            "source": q.source,
            "answered_at": q.answered_at,
            "context": q.context,
        },
    }


def _human_answer_actor(actor: str) -> str:
    """Resolve a human answerer without allowing an agent run to claim one."""
    from src.journal.context import get_run_context

    actor = actor.strip()
    if (
        get_run_context()["agent"]
        or not actor
        or actor == "human:"
        or actor.startswith(("agent:", "system:"))
    ):
        return ""
    return actor if actor.startswith("human:") else f"human:{actor}"


_CLOSE_ANSWERS = frozenset({"close", "closed", "not_a_bug", "won't fix", "wontfix"})


@implements("COM-2158.answer_verification_question")
def is_verification_question(context: dict) -> bool:
    """True for a question about the verification of a requirement."""
    return str((context or {}).get("kind") or "").startswith("verif")


@implements("COM-2158.answer_verification_question")
def is_close_answer(answer: str) -> bool:
    """True when ``answer`` asks to close instead of fixing criterion or code."""
    return answer.strip().lower() in _CLOSE_ANSWERS


@implements(
    "COM-1850",
    "MOD-001.close_source_not_a_bug",
    "COM-2158.retire_source_keep_requirement",
)
def _close_source_not_a_bug(project_path: str, source_id: str, actor: str) -> str:
    """A human's ``not_a_bug`` answer deprecates the question's source, with
    ``human:<actor>`` as the actor of the status change. An agent answer (an
    ambient agent role in the run context) closes nothing. Returns the
    deprecated source id, or ``""`` when nothing was closed.

    Only the source changes status; the requirements derived from it are
    never read or written here and stay in the model.




    """
    from src.journal.context import status_provenance
    from src.storage.filesystem import shared_storage
    from src.storage.models import ElementStatus

    human = _human_answer_actor(actor)
    if not source_id.startswith("SRC-") or not human:
        return ""
    storage = shared_storage(project_path)
    try:
        element = storage.read_element(source_id)
    except KeyError:
        return ""
    if element.aspect != "sources" or element.status == ElementStatus.DEPRECATED:
        return ""
    element.status = ElementStatus.DEPRECATED
    storage.write_element(
        element,
        intent="update",
        actor=human,
        run_id=status_provenance()["run_id"],
    )
    return source_id


def _analysis_accepted(attributes: dict) -> bool:
    analysis = (attributes or {}).get("analysis") or {}
    return (analysis.get("validation") or {}).get("verdict") == "accept"


@implements("COM-2395", "COM-2395.close_claim_not_a_bug")
def close_claim_not_a_bug(project_path: str, source_id: str, claim_id: str) -> dict:
    """A coordinator ``not_a_bug`` verdict on one claim of a source closes that
    claim only; the status of the source never changes and its plans keep
    running. When the source is ``owner_approved`` with an accepted analysis,
    nothing is closed: exactly one owner question names the source, the claim
    and the verdict (a repeat of the verdict reuses the open question).



    """
    from src.agents.questions import QuestionList
    from src.storage.filesystem import shared_storage
    from src.storage.models import ElementStatus

    storage = shared_storage(project_path)
    try:
        source = storage.read_element(source_id)
    except KeyError:
        return {"status": "error", "message": f"No source {source_id}"}
    attrs = source.attributes or {}
    if attrs.get("owner_approved") is True and _analysis_accepted(attrs):
        question = QuestionList(Path(project_path)).ask(
            "coordinator",
            f"Verdict not_a_bug on claim {claim_id} would close the owner_approved "
            f"source {source_id}; only the owner closes it. Close {source_id}?",
            ["close", "keep"],
            context={
                "kind": "source_needs_decision",
                "source_id": source_id,
                "claim_id": claim_id,
                "verdict": "not_a_bug",
            },
            source=source_id,
            audience="owner",
        )
        return {"status": "owner_question", "question_id": question.id}
    try:
        claim = storage.read_element(claim_id)
    except KeyError:
        return {"status": "error", "message": f"No claim {claim_id}"}
    if claim.status != ElementStatus.DEPRECATED:
        claim.status = ElementStatus.DEPRECATED
        storage.write_element(claim, intent="update", actor="agent:coordinator")
    return {"status": "ok", "claim_closed": claim_id}


@implements(
    "COM-181",
    "COM-180",
    "COM-430",
    "COM-1493",
    "COM-1850",
    "COM-1948",
    "COM-2158.answer_verification_question",
    "COM-913",
    "COM-1834",
    note="an id naming no question changes nothing.; keep the decision pending for a human. Publishing; a question about the; no document to apply: the question stays; publish the correction before the answer",
)
async def answer_question_tool(
    project_path: str,
    question_id: str,
    answer: str,
    actor: str = "operator",
    correction: str = "",
) -> dict:
    """Answer an agent's question.

    Updates the question status to "answered" in questions.jsonl.

    A cross-validation question is the exception: its answer runs through
    the delivery plugin's ``dispatch_validation_answer``, the
    single deterministic option -> action handler (COM-430). A text matching
    none of the options leaves the question open with the parse error and
    the options returned here instead of being stored as an answer
    (COM-181). ``accept`` applies the saved ``AnalysisDoc`` and carries the
    human verdict (COM-180); ``retry`` and ``not_a_bug`` close the question
    without applying or delegating anything from here.

    ``correction`` saves operator prose with ``retry`` before the answer
    requeues the source, and with ``retry`` or ``accept`` the handler appends
    it to the source as a dated ``Correction (operator)`` section
    (COM-1493). A cross-validation answer must remain an exact option.
    Other questions accept free-text answers and retain the correction in
    their context so the requeued task can carry it alongside the answer
    (COM-1834).

    A human's ``not_a_bug`` answer to a ``source_needs_decision`` question
    deprecates that source under ``human:<actor>``. Agent attempts leave the
    decision open for a human (COM-1850).






    """
    from src.agents.questions import QuestionList
    from src.extensions.registry import get_extension

    delivery = get_extension("delivery")
    ql = QuestionList(Path(project_path))
    open_question = ql.get(question_id)
    if open_question is None:
        return {
            "status": "error",
            "question_id": question_id,
            "message": f"No question with id {question_id} exists",
        }

    # an agent's answer would let a delivery consumer close the source later.
    if (
        open_question is not None
        and open_question.status == "open"
        and open_question.context.get("kind") == "source_needs_decision"
        and answer.strip().lower() == "not_a_bug"
        and not _human_answer_actor(actor)
    ):
        return {
            "status": "error",
            "question_id": question_id,
            "question_status": "open",
            "message": "A human must answer not_a_bug to close this source.",
        }

    # verification of a requirement is never answered close: the requirement
    # stays and the answer fixes the criterion or the code.
    if (
        open_question.status == "open"
        and is_verification_question(open_question.context)
        and is_close_answer(answer)
    ):
        return {
            "status": "error",
            "question_id": question_id,
            "question_status": "open",
            "message": (
                "A verification question is never answered close; "
                "fix the criterion or the code instead."
            ),
        }
    # Without the delivery plugin nothing is a cross-validation question
    # (``None`` is falsy) and the answer is stored as given.
    if (
        open_question is not None
        and open_question.status == "open"
        and delivery.is_validation_question(open_question.options)
    ):
        ACCEPT_OPTION = delivery.validation_accept_option()
        if answer.strip().lower() == "retry" and correction.strip():
            # Publish the prose before answering can requeue this source.
            ql.update_context(question_id, correction=correction.strip())
        outcome = delivery.dispatch_validation_answer(
            ql,
            question_id,
            answer,
            actor=actor,
            project_path=project_path,
            correction=correction.strip(),
        )
        if not outcome.parsed:
            return {
                "status": "error",
                "question_id": question_id,
                "question_status": "open",
                "options": list(outcome.options),
                "message": outcome.message,
            }
        result = {
            "status": "ok",
            "question_id": question_id,
            "message": f"Question {question_id} answered: {outcome.option}",
        }
        if outcome.option != ACCEPT_OPTION:
            return result
        if outcome.verdict is None:
            # open and the message names the missing doc id/path.
            return {
                "status": "error",
                "question_id": question_id,
                "question_status": "open" if outcome.question_open else "answered",
                "option": ACCEPT_OPTION,
                "delegate_analysis": False,
                "message": outcome.message,
            }
        return {
            **result,
            "option": ACCEPT_OPTION,
            "apply_analysis": outcome.apply_analysis,
            "delegate_analysis": False,
            "verdict": outcome.verdict.verdict,
            "by": outcome.verdict.by,
            "overrides": outcome.verdict.overrides,
            "accept_verdict_ref": outcome.accept_verdict_ref,
            "gate_marks": list(outcome.gate_marks),
        }

    if (
        open_question is not None
        and open_question.status == "open"
        and correction.strip()
    ):
        # requeues the source, so the requeued payload carries it.
        ql.update_context(question_id, correction=correction.strip())
    q = ql.answer(question_id, answer, actor=actor)
    if q:
        result = {
            "status": "ok",
            "question_id": q.id,
            "message": f"Question {q.id} answered",
        }
        if (
            q.context.get("kind") == "source_needs_decision"
            and answer.strip().lower() == "not_a_bug"
        ):
            closed = _close_source_not_a_bug(project_path, q.source, actor)
            if closed:
                result["source_deprecated"] = closed
        return result
    return {
        "status": "error",
        "message": f"Question {question_id} has been answered and removed from queue",
    }


# ======================================================================
# ToolDef — JSON Schema for function calling
# ======================================================================


QUESTIONS_RO_TOOLS: list[ToolDef] = [
    ToolDef(
        name="list_questions",
        description="[Agent] Show open agent questions from questions.jsonl. status=all — all questions.",
        parameters=_params(
            {
                "project_path": {
                    "type": "string",
                    "description": "Path to project root",
                },
                "status": {
                    "type": "string",
                    "description": "open (pending answer) from all agents",
                },
            },
            ["project_path"],
        ),
    ),
    ToolDef(
        name="get_question",
        description="[Agent] One question in full by id (text, answer, options, "
        "context), whatever its status.",
        parameters=_params(
            {
                "project_path": {
                    "type": "string",
                    "description": "Path to project root",
                },
                "question_id": {
                    "type": "string",
                    "description": "Question ID (e.g., Q-0001)",
                },
            },
            ["project_path", "question_id"],
        ),
    ),
]

QUESTIONS_RW_TOOLS: list[ToolDef] = [
    ToolDef(
        name="answer_question",
        description="Dismiss a question from questions.jsonl. Sets the question status to answered.",
        parameters=_params(
            {
                "project_path": {
                    "type": "string",
                    "description": "Path to project root",
                },
                "question_id": {
                    "type": "string",
                    "description": "Question ID (e.g., Q-0001)",
                },
                "answer": {"type": "string", "description": "Answer text"},
                "actor": {
                    "type": "string",
                    "description": "Who answers (recorded as human:<actor>)",
                },
                "correction": {
                    "type": "string",
                    "description": "Corrective context alongside the answer, including affected element ids. Cross-validation answers still require an exact option.",
                },
            },
            ["project_path", "question_id", "answer"],
        ),
    ),
]


# ======================================================================
# Handler registration
# ======================================================================


def add_question_tools_handlers(
    handlers: dict[str, Callable],
    source_dir: str | None = None,
) -> None:
    """Add question tool handlers to the handlers dict."""
    sd = source_dir or ""
    proj_path = str(Path(sd).parent) if sd else ""

    def _list_questions(project_path: str = "", status: str = "open") -> Any:
        return list_questions_tool(project_path or proj_path, status)

    def _get_question(project_path: str = "", question_id: str = "") -> Any:
        return get_question_tool(project_path or proj_path, question_id)

    def _request_clarification(
        project_path: str = "",
        agent: str = "",
        question: str = "",
        options: Any = None,
    ) -> Any:
        return ask_question_tool(project_path or proj_path, agent, question, options)

    def _answer_question(
        project_path: str = "",
        question_id: str = "",
        answer: str = "",
        actor: str = "operator",
        correction: str = "",
    ) -> Any:
        return answer_question_tool(
            project_path or proj_path, question_id, answer, actor, correction
        )

    entries: dict[str, Callable[..., Any]] = {
        "list_questions": _list_questions,
        "get_question": _get_question,
        "request_clarification": _request_clarification,
        "answer_question": _answer_question,
    }
    handlers.update(entries)
