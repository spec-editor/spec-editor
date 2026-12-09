"""Card metadata stays available without replaying events per request (COM-515)."""

from src.journal.models import JournalEvent
from src.journal.projections.card_details import CardDetailsProjection


def test_card_details_incremental_fold_matches_replay():
    projection = CardDetailsProjection()
    events = [
        JournalEvent(
            seq=1,
            kind="plan/applied",
            ts="2026-10-20T10:00:00Z",
            elements=["COM-1"],
            payload={
                "plan_id": "P",
                "tasks": [
                    {
                        "id": "T1",
                        "goal": "Implement card\nDetails",
                        "acceptance": ["COM-1#AC-1"],
                    },
                    {"id": "FIX-1", "ac_ref": "COM-1#AC-1", "goal": "Fix"},
                ],
            },
        ),
        JournalEvent(
            seq=2,
            kind="task/verify",
            ts="2026-10-20T10:00:01Z",
            elements=["COM-1"],
            run_id="R",
            payload={
                "verdict": "pass",
                "acceptance_results": [{"ref": "COM-1#AC-1", "passed": True}],
            },
        ),
    ]
    state = projection.initial()
    for event in events:
        state = projection.fold(state, event)
    assert state["plans"]["P"]["T1"] == {"goal": "Implement card", "fix_rounds": 1}
    assert state["plans"]["P"]["FIX-1"]["fix_rounds"] == 0
    assert state["elements"]["COM-1"]["verify"]["run_id"] == "R"
    assert "OTHER" not in state["elements"]
    resumed = projection.fold(
        projection.fold(projection.initial(), events[0]), events[1]
    )
    assert resumed == state
