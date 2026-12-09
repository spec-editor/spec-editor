""""""

from src.agents.duty_runtime import detect_duty_findings
from src.tracing import implements_module

implements_module("COM-1678")


def test_detect_duty_findings_journals_each_detection():
    events = []
    proj = {
        "loop": {"alive": False},
        "plans": [{"id": "PLAN-1", "ready": 2, "queued": 0}],
        "disk_below_guard": {"free_gb": 1},
        "default_provider_roles": ["analyst"],
    }
    out = detect_duty_findings(proj, lambda n, p: events.append((n, p)))
    assert {f["check"] for f in out} == {
        "loop-down",
        "zero-dispatch",
        "disk-below-guard",
        "default-provider-fallback",
    }
    assert all(
        n == "duty/finding" and {"check", "subject", "evidence"} <= p.keys()
        for n, p in events
    )
    assert detect_duty_findings({"loop": {"alive": True}}, lambda n, p: None) == []
