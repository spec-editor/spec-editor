from src.feedback.deadlock import Attempt, detect_deadlock
from src.journal.store import load_events

SAME = Attempt("boom", "h1")


def test_technical_deadlock_detected_after_three(tmp_path):
    assert detect_deadlock(tmp_path, "T", [SAME, SAME], action="replan") is None
    d = detect_deadlock(tmp_path, "T", [SAME] * 3, action="replan")
    assert d and d.action == "replan"
    assert [e.kind for e in load_events(tmp_path)] == ["deadlock/detected"]


def test_technical_deadlock_not_when_code_changed(tmp_path):
    seq = [SAME, Attempt("boom", "h2"), SAME]
    assert detect_deadlock(tmp_path, "T", seq) is None
    assert load_events(tmp_path) == []


def test_deadlock_detected_custom_threshold(tmp_path):
    assert detect_deadlock(tmp_path, "T", [SAME] * 2, threshold=2)
