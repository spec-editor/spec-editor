from src.agents.operator_on_duty import report_claim_under_pause


def test_claim_under_pause():
    got = []
    assert report_claim_under_pause("coding", "T1", 130.0, {"*"}, 100.0, got.append)
    assert "SRC-BUG-675" in got[0] and "wildcard-claim<2m" in got[0]
    assert not report_claim_under_pause(
        "coding", "T1", 130.0, {"tester"}, None, got.append
    )
    assert report_claim_under_pause("tester", "T2", 500.0, {"tester"}, None, got.append)
    assert "wildcard-claim" not in got[1]
