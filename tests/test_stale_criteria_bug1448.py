""""""

from src.agents.open_core_analysis import check_analysis_doc
from src.agents.questions import QuestionList
from src.tracing import implements_module

implements_module(
    "COM-2276", "COM-2277", note="stale criteria after a moved behaviour."
)


class _Storage:
    def exists(self, ref):
        return True


def _doc(mode):
    el = {
        "aspect": "contracts",
        "element_type": "contract",
        "title": "Old matrix",
        "status": "deprecated",
        "acceptance": [{"id": "AC-1", "kind": "manual"}],
    }
    if mode:
        el["acceptance_mode"] = mode
    return {"elements": [el]}


def test_kept_criterion_of_deprecated_is_flagged():
    res = check_analysis_doc(_Storage(), _doc(None))
    assert any("AC-1" in v for v in res["violations"])


def test_replace_mode_is_not_flagged():
    assert check_analysis_doc(_Storage(), _doc("replace"))["ok"]


def test_stale_criterion_is_one_question(tmp_path):
    q = QuestionList(tmp_path).ask_stale_criterion(
        "analyst", "CON-039", "AC-1", "PLAN-1"
    )
    assert "CON-039" in q.question and "AC-1" in q.question
    assert q.context["stale_criterion"] == "AC-1"
