from src.agents.questions import QuestionList
from src.mcp.journal_tools import inbox


def test_badge(tmp_path):
    ql = QuestionList(tmp_path)
    ql.ask(
        "agent:operator-on-duty",
        "report",
        ["acknowledge"],
        audience="owner",
        source="X-1",
    )
    ql.ask("analyst", "decide?", ["a", "b"], audience="owner", source="X-2")
    r = inbox(tmp_path, answered_since="2000-01-01T00:00:00+00:00")
    assert r["open_count"] == 1
    assert [q["id"] for q in inbox(tmp_path)["questions"]] == [
        q["id"] for q in r["questions"] if not q.get("handled")
    ]
    r = inbox(
        tmp_path, answered_since="2000-01-01T00:00:00+00:00", include_handled=True
    )
    assert [q.get("handled", False) for q in r["questions"]] == [True, False]
