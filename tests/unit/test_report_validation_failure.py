""""""

from datetime import UTC, datetime

from src.agents.questions import QuestionList
from src.mcp import continuous_validation as cv
from src.tracing import implements_module, verifies

implements_module(
    "COM-2041",
    "COM-2817",
    note="a failed validation is reported once to the operator and recorded.",
)


def _boom():
    raise RuntimeError("no store")


def test_report_names_the_cause(tmp_path):
    qid = cv.report_validation_failure(
        tmp_path, "RuntimeError: boom", at=datetime(2026, 1, 1, tzinfo=UTC)
    )
    open_q = [q for q in QuestionList(tmp_path).list_open() if q.id == qid]
    assert len(open_q) == 1
    assert open_q[0].audience == "team"
    assert open_q[0].category == "technical"
    assert open_q[0].context["cause"] == "RuntimeError: boom"
    assert open_q[0].context["failed_at"].startswith("2026-01-01")


@verifies("COM-2041", "COM-2817")
def test_hourly_failure_is_recorded_with_time_and_reported(tmp_path, monkeypatch):
    events, reports = [], []
    monkeypatch.setattr(cv, "_due", lambda *a: True)
    monkeypatch.setattr(cv, "emit_op_event", lambda *a, **k: events.append((a, k)))
    monkeypatch.setattr(
        cv, "report_validation_failure", lambda p, c, at=None: reports.append(c)
    )

    now = datetime(2026, 1, 1, 10, tzinfo=UTC)
    out = cv.run_continuous_validation(
        tmp_path, metrics=dict, validate=_boom, tick_at=now
    )
    assert (
        out["failed"] == "RuntimeError: no store" and out["run_at"] == now.isoformat()
    )
    assert reports == ["RuntimeError: no store"]
    assert events[0][1]["operation"] == "report_validation_failure"
