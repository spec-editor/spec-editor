""""""

from src.agents.questions import QuestionList
from src.mcp.continuous_validation import FINDING_KIND, raise_validation_findings
from src.tracing import implements_module, verifies

implements_module(
    "COM-2039",
    note="one deduplicated analysis-team task per finding, closed when gone.",
)


def _open(tmp_path):
    return [
        q
        for q in QuestionList(tmp_path).list_open()
        if (q.context or {}).get("kind") == FINDING_KIND
    ]


def test_one_task_per_finding_naming_elements(tmp_path):
    out = raise_validation_findings(
        tmp_path,
        ["REQ-1 has no parent"],
        ["orphans"],
        {"orphans": {"elements": ["MOD-2"]}},
    )
    assert len(out["raised"]) == 2
    texts = " ".join(q.text if hasattr(q, "text") else str(q) for q in _open(tmp_path))
    assert "REQ-1" in texts and "MOD-2" in texts


def test_open_finding_is_not_duplicated_and_gone_one_is_closed(tmp_path):
    raise_validation_findings(tmp_path, ["REQ-1 has no parent"], [], {})
    again = raise_validation_findings(tmp_path, ["REQ-1 has no parent"], [], {})
    assert again == {"raised": [], "closed": []}
    assert len(_open(tmp_path)) == 1
    later = raise_validation_findings(tmp_path, [], [], {})
    assert len(later["closed"]) == 1
    assert _open(tmp_path) == []


@verifies(
    "COM-2038", note="equal messages on different elements or links stay actionable."
)
def test_each_validation_error_has_its_own_stable_work_item(tmp_path):
    """"""
    errors = [
        {"element_id": "MOD-1", "field": "parent", "message": "Missing link"},
        {"element_id": "MOD-2", "field": "parent", "message": "Missing link"},
        {"element_id": "MOD-2", "field": "derived_from", "message": "Missing link"},
    ]
    first = raise_validation_findings(tmp_path, errors, [], {})
    assert len(first["raised"]) == len(_open(tmp_path)) == 1  # one rule, one group
    group = _open(tmp_path)[0]
    assert group.agent == "analysis-coordinator" and group.audience == "team"
    assert group.context["element_ids"] == ["MOD-1", "MOD-2"]
    # Reordering errors or serialized fields does not create new work.
    reordered = [dict(reversed(list(error.items()))) for error in reversed(errors)]
    assert raise_validation_findings(tmp_path, reordered, [], {}) == {
        "raised": [],
        "closed": [],
    }
    later = raise_validation_findings(tmp_path, errors[1:], [], {})
    assert later["raised"] == [] and later["closed"] == []
    assert _open(tmp_path)[0].context["element_ids"] == ["MOD-2"]
