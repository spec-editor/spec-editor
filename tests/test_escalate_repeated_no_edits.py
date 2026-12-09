from src.agents.operator_on_duty import escalate_repeated_no_edits
from src.tracing import verifies


@verifies("COM-1661")
def test_escalates_on_second_same_hash():
    """"""
    inc, sent = [], []
    assert escalate_repeated_no_edits(
        "T-1", ["h", "h"], "rep", inc.append, lambda t, r: sent.append((t, r))
    )
    assert len(inc) == 1 and "T-1" in inc[0] and sent == [("T-1", "rep")]


@verifies("COM-1661")
def test_no_escalation_for_different_hash():
    """"""
    inc, sent = [], []
    assert not escalate_repeated_no_edits(
        "T-1", ["a", "b"], "rep", inc.append, lambda t, r: sent.append(r)
    )
    assert not inc and not sent


@verifies("COM-1661")
def test_escalate_repeated_no_edits_single_incident_no_third_return():
    """"""
    inc, sent = [], []
    refusals = ["h"]
    assert not escalate_repeated_no_edits(
        "T-1", refusals, "rep", inc.append, lambda t, r: sent.append(r)
    )
    refusals.append("h")
    # True means the caller must not return the task to the coder again
    assert escalate_repeated_no_edits(
        "T-1", refusals, "rep", inc.append, lambda t, r: sent.append(r)
    )
    assert len(inc) == 1 and sent == ["rep"]
