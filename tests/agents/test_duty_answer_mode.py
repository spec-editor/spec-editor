"""Owner 21.10 (R5): the duty agent answers whitelisted escalations when duty.answer_mode is on."""

from src.agents import operator_on_duty
from src.agents.questions import Question, QuestionList
from src.tracing import verifies


def _ask(ql, text, context=None):
    return ql.ask(
        "analysis-coordinator",
        f"[team:analysis][SRC-1] {text}",
        ["accept", "retry", "not_a_bug"],
        context={"routing_tags": ["team:analysis"], **(context or {})},
        category="technical",
        audience="team",
    )


def test_empty_findings_class_accepts():
    q = Question(question="Analysis of SRC-1 refused by cross-validation: no findings.")
    assert operator_on_duty.classify_escalation(q) == "3c0"
    q = Question(question="Analysis of SRC-1 refused by cross-validation: 1 coverage.")
    assert operator_on_duty.classify_escalation(q) == "3c"


def test_answer_mode_off_by_default_only_proposes(tmp_path, monkeypatch):
    monkeypatch.setattr("src.journal.context.emit", lambda *a, **k: None)
    (tmp_path / "local.yaml").write_text(
        "duty:\n  answer_mode: false\n", encoding="utf-8"
    )
    ql = QuestionList(tmp_path)
    q = _ask(ql, "Analysis refused by cross-validation: no findings.")
    out = operator_on_duty.run_duty_proposals(ql)
    assert out and out[0]["answer"] == "accept"
    assert any(x.id == q.id for x in ql.list_open())


def test_answer_mode_on_answers_whitelisted(bound_project, tmp_path, monkeypatch):
    monkeypatch.setattr("src.journal.context.emit", lambda *a, **k: None)
    (tmp_path / "local.yaml").write_text(
        "duty:\n  answer_mode: true\n", encoding="utf-8"
    )
    ql = QuestionList(tmp_path)
    q = _ask(ql, "Analysis refused by cross-validation: no findings.")
    operator_on_duty.run_duty_proposals(ql)
    assert all(x.id != q.id for x in ql.list_open())


def _intake(ql, sid):
    return ql.ask(
        "analysis-coordinator",
        f"[team:analysis][{sid}] which elements does this source affect?",
        ["analyze", "not_a_bug", "duplicate"],
        category="product",
        audience="team",
    )


def test_intake_of_owner_approved_source_is_answered_analyze(
    bound_project, tmp_path, monkeypatch
):
    monkeypatch.setattr("src.journal.context.emit", lambda *a, **k: None)
    (tmp_path / "local.yaml").write_text(
        "duty:\n  answer_mode: true\n", encoding="utf-8"
    )
    src = tmp_path / "aspects" / "sources"
    src.mkdir(parents=True)
    (src / "SRC-901.md").write_text(
        "---\nid: SRC-901\nowner_approved: true\n---\nbody\n", encoding="utf-8"
    )
    (src / "SRC-902.md").write_text(
        "---\nid: SRC-902\nowner_approved: false\n---\nbody\n", encoding="utf-8"
    )
    ql = QuestionList(tmp_path)
    approved = _intake(ql, "SRC-901")
    other = _intake(ql, "SRC-902")
    operator_on_duty.run_duty_proposals(ql)
    open_ids = {x.id for x in ql.list_open()}
    assert approved.id not in open_ids
    assert other.id in open_ids


def _rounds(ql, n):
    return _ask(
        ql,
        "Analysis refused by cross-validation: 1 coverage. Accumulated validator remarks (15): x",
        {"verdict_ref": {"attempt": n, "max_attempts": 3}},
    )


def test_round_limit_escalates_instead_of_retry(bound_project, tmp_path, monkeypatch):
    monkeypatch.setattr("src.journal.context.emit", lambda *a, **k: None)
    (tmp_path / "local.yaml").write_text(
        "duty:\n  answer_mode: true\n", encoding="utf-8"
    )
    ql = QuestionList(tmp_path)
    q = _rounds(ql, 3)
    assert operator_on_duty.run_duty_proposals(ql) == []
    assert q.id in {x.id for x in ql.list_open()}


def test_below_round_limit_answers_retry(bound_project, tmp_path, monkeypatch):
    monkeypatch.setattr("src.journal.context.emit", lambda *a, **k: None)
    (tmp_path / "local.yaml").write_text(
        "duty:\n  answer_mode: true\n", encoding="utf-8"
    )
    ql = QuestionList(tmp_path)
    q = _rounds(ql, 1)
    out = operator_on_duty.run_duty_proposals(ql)
    assert out[0]["answer"] == "retry"
    assert q.id not in {x.id for x in ql.list_open()}


# SRC-BUG-836 (operator 24.10): a no_edits refusal is class 3g, and 3d/3g are retried once per plan task.
def _incident(ql, text, element_ids):
    return ql.ask(
        "delivery-coordinator",
        f"[team:delivery][{','.join(element_ids)}] {text}",
        ["retry", "refine", "close"],
        context={"routing_tags": ["team:delivery"], "element_ids": element_ids},
        category="technical",
        audience="team",
    )


def test_no_edits_refusal_is_class_3g_and_task_ref_parses():
    q = Question(
        question="Delivery incident: task T2 was refused as no_edits twice in a row.\n— plan PLAN-REQ-9-ab12, task T2"
    )
    assert operator_on_duty.classify_escalation(q) == "3g"
    assert operator_on_duty.task_ref(q.question) == ("PLAN-REQ-9-ab12", "T2")
    assert operator_on_duty.task_ref(
        "Task FIX-2 of plan PLAN-COM-1-cd34 is out of attempts"
    ) == ("PLAN-COM-1-cd34", "FIX-2")


def test_no_edits_retried_once_per_plan_task(bound_project, tmp_path, monkeypatch):
    monkeypatch.setattr("src.journal.context.emit", lambda *a, **k: None)
    (tmp_path / "local.yaml").write_text(
        "duty:\n  answer_mode: true\n", encoding="utf-8"
    )
    ql = QuestionList(tmp_path)
    text = "Delivery incident: task T2 was refused as no_edits twice in a row.\n— plan PLAN-REQ-9-ab12, task T2"
    first = _incident(ql, text, ["REQ-9"])
    operator_on_duty.run_duty_proposals(ql)
    assert first.id not in {x.id for x in ql.list_open()}
    second = _incident(ql, text + "\n— attempt 4", ["REQ-9"])
    operator_on_duty.run_duty_proposals(ql)
    assert second.id in {
        x.id for x in ql.list_open()
    }  # the second escalation of the same task waits for a human
    other = _incident(ql, text.replace("PLAN-REQ-9-ab12", "PLAN-REQ-8-ef56"), ["REQ-8"])
    operator_on_duty.run_duty_proposals(ql)
    assert other.id not in {x.id for x in ql.list_open()}


def test_parked_elements_are_never_retried(bound_project, tmp_path, monkeypatch):
    monkeypatch.setattr("src.journal.context.emit", lambda *a, **k: None)
    monkeypatch.setattr(
        operator_on_duty, "elements_parked", lambda project, ids: "COM-7" in ids
    )
    (tmp_path / "local.yaml").write_text(
        "duty:\n  answer_mode: true\n", encoding="utf-8"
    )
    ql = QuestionList(tmp_path)
    q = _incident(
        ql,
        "Task T1 of plan PLAN-COM-7-aa11 is out of attempts; it will not be re-queued.",
        ["COM-7"],
    )
    operator_on_duty.run_duty_proposals(ql)
    assert q.id in {x.id for x in ql.list_open()}


def test_unreadable_round_count_is_handed_over(bound_project, tmp_path, monkeypatch):
    monkeypatch.setattr("src.journal.context.emit", lambda *a, **k: None)
    (tmp_path / "local.yaml").write_text(
        "duty:\n  answer_mode: true\n", encoding="utf-8"
    )
    ql = QuestionList(tmp_path)
    q = _ask(
        ql,
        "Analysis refused by cross-validation: 1 coverage. Accumulated validator remarks (15): x",
    )
    assert operator_on_duty.run_duty_proposals(ql) == []
    assert q.id in {x.id for x in ql.list_open()}


@verifies(
    "COM-1283",
    note="a handover duty/escalated (no question text) must not break the duty projection,",
)
def test_duty_projection_loads_after_round_limit_handover_and_duty_proposes(
    bound_project, tmp_path
):
    """
    so the pass still journals a duty/proposal for a team question; isolated project, llm.models in local.yaml."""
    from src.journal.projections import load_projection
    from src.journal.reader import JournalReader

    (tmp_path / "local.yaml").write_text(
        "llm:\n  models:\n    - alias: acc1\n      provider: anthropic\n      model: claude-sonnet-5-5\n",
        encoding="utf-8",
    )
    ql = QuestionList(tmp_path)
    _rounds(
        ql, 99
    )  # past the retry limit -> journals duty/escalated with {question_id, rounds, note}
    _ask(ql, "Analysis refused by cross-validation: no findings.")
    operator_on_duty.run_duty_proposals(ql)
    kinds = [
        e.kind
        for e in JournalReader(tmp_path).iter_events(
            kinds=["duty/escalated", "duty/proposal"]
        )
    ]
    assert "duty/escalated" in kinds and "duty/proposal" in kinds
    state = load_projection(
        tmp_path, "duty"
    )  # raised ProjectionGetError('question') before the fix
    assert state["actions"][0]["outcome"] == "human-escalation"


def test_round_limit_handover_preserves_cause_and_does_not_loop(
    bound_project, tmp_path
):
    """A 3c handover with context['cause'] must not trigger duty/reevaluate on subsequent passes."""
    from src.journal.reader import JournalReader

    ql = QuestionList(tmp_path)
    q = ql.ask(
        "analysis-coordinator",
        "Analysis refused by cross-validation: 1 coverage. Accumulated validator remarks (2): x",
        options=["retry", "accept"],
        audience="team",
        category="technical",
        context={"cause": "SRC-1: coverage failed"},
    )
    operator_on_duty.run_duty_proposals(ql)
    operator_on_duty.run_duty_proposals(ql)
    operator_on_duty.run_duty_proposals(ql)

    events = list(
        JournalReader(tmp_path).iter_events(kinds=["duty/escalated", "duty/reevaluate"])
    )
    escalated = [e for e in events if e.kind == "duty/escalated"]
    reevaluated = [e for e in events if e.kind == "duty/reevaluate"]
    assert len(escalated) == 1
    assert len(reevaluated) == 0

    # Changing the cause still triggers one re-evaluation and one fresh handover.
    current = next(x for x in ql.list_open() if x.id == q.id)
    assert current.context["proposal"]["cause"] == "SRC-1: coverage failed"
    ql._store.update(
        q.id, context={**current.context, "cause": "SRC-1: new coverage remark"}
    )
    operator_on_duty.run_duty_proposals(ql)
    events_after = list(
        JournalReader(tmp_path).iter_events(kinds=["duty/escalated", "duty/reevaluate"])
    )
    assert sum(1 for e in events_after if e.kind == "duty/reevaluate") == 1
    assert sum(1 for e in events_after if e.kind == "duty/escalated") == 2


def test_delivery_doc_verification_traceback_not_classified_as_3c():
    """A delivery verification escalation whose traceback mentions cross-validation is not class 3c."""
    q = Question(
        agent="delivery-coordinator",
        question=(
            "[team:delivery][COM-2924] document verification failed 2 times in a row "
            "(E   _ValidationBlocked: analysis blocked by cross-validation)"
        ),
        context={"kind": "doc_verification_park", "element_id": "COM-2924"},
    )
    assert operator_on_duty.classify_escalation(q) is None
