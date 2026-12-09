from src.agents.questions import QuestionList
from src.agents.sre import (
    SRE_OPTIONS,
    SreBudget,
    apply_sre_verdict,
    collect_sre_batch,
    escalate,
    sre_run_batch,
)
from src.tracing import verifies


def test_batch_and_run(tmp_path):
    inc = [
        {"signature": "a", "updated_at": 5, "samples": ["x"]},
        {"signature": "", "updated_at": 5},
    ]
    batch = collect_sre_batch(inc, 1, lambda i: ["SRC-1"])
    assert len(batch) == 1
    calls = []
    reply = '[{"signature":"a","verdict":"new","summary":"s","severity":"high"}]'
    v = sre_run_batch(
        batch,
        call_llm=lambda p, t: (calls.append(t) or reply, 0.01),
        budget=SreBudget(),
    )
    assert len(calls) == 1 and v[0]["verdict"] == "new"
    ql = QuestionList(tmp_path)
    assert escalate(v, ql, batch) == 1
    v[0]["summary"] = "s2"
    assert escalate(v, ql, batch) == 1
    (q,) = ql.list_open()
    assert (
        "s2" in q.question and "evidence: x" in q.question and q.options == SRE_OPTIONS
    )
    filed = []
    apply_sre_verdict(
        v[0],
        inc[0],
        link_and_close=None,
        add_observation=None,
        file_bug=lambda t, c: filed.append(t),
    )
    assert filed == ["s2"]


def test_over_budget_no_call():
    b = SreBudget(0.005)
    assert (
        sre_run_batch([{"signature": "a"}], call_llm=lambda p, t: 1 / 0, budget=b)
        is None
    )


def _v(sig, *, suspicion=False, severity="low", verdict="new", summary="s"):
    return {
        "signature": sig,
        "verdict": verdict,
        "target": "",
        "summary": summary,
        "severity": severity,
        "suspicion": suspicion,
    }


@verifies("COM-963")
def test_escalate_one_question_per_incident_with_evidence(tmp_path):
    """"""
    batch = [
        {"signature": "a", "samples": ["err a1", "err a2"], "status": "open"},
        {"signature": "b", "samples": ["err b"], "status": "open"},
        {"signature": "c", "samples": ["err c"], "status": "open"},
    ]
    before = [dict(i) for i in batch]
    verdicts = [
        _v("a", suspicion=True, summary="leak"),
        _v("b", severity="high", summary="crash"),
        _v("c"),
    ]
    ql = QuestionList(tmp_path)
    assert escalate(verdicts, ql, batch) == 2
    qs = {q.source: q for q in ql.list_open()}
    assert set(qs) == {"sre:a", "sre:b"}
    assert qs["sre:a"].question == (
        "SRE on duty suspects leak; evidence: err a1; err a2; options: file source / known / ignore"
    )
    assert "evidence: err b" in qs["sre:b"].question
    assert all(q.options == SRE_OPTIONS and q.agent == "sre" for q in qs.values())
    assert batch == before  # no status changes, nothing filed


@verifies("COM-963")
def test_escalate_repeat_updates_open_question_in_place(tmp_path):
    """"""
    ql = QuestionList(tmp_path)
    escalate(
        [_v("a", suspicion=True, summary="first")],
        ql,
        [{"signature": "a", "samples": ["x"]}],
    )
    (q1,) = ql.list_open()
    escalate(
        [_v("a", suspicion=True, summary="second")],
        ql,
        [{"signature": "a", "samples": ["y"]}],
    )
    (q2,) = ql.list_open()
    assert q2.id == q1.id
    assert (
        "second" in q2.question
        and "evidence: y" in q2.question
        and "first" not in q2.question
    )
    ql._store.update(
        q2.id, status="answered", answer="ignore"
    )  # bypass the requeue hook
    escalate(
        [_v("a", suspicion=True, summary="third")],
        ql,
        [{"signature": "a", "samples": ["z"]}],
    )
    (q3,) = ql.list_open()
    assert q3.id != q1.id and "third" in q3.question


def test_batch_started_on_detector_suspicion():
    calls = []
    out = sre_run_batch(
        [{"signature": "a"}, {"signature": "b"}],
        call_llm=lambda p, t: (
            calls.append(t) or '[{"signature":"a","verdict":"new","summary":"s"}]',
            0.01,
        ),
        budget=SreBudget(),
    )
    assert len(calls) == 1 and out and out[0]["signature"] == "a"
