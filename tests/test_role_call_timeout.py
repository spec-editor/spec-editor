"""Role-call timeout: class mapping and load correction."""

from __future__ import annotations

import pytest

from src.providers import role_timeout as rt
from src.tracing import implements_module

implements_module("COM-274", "COM-275")


class _Log:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict]] = []

    def warning(self, event: str, **kw) -> None:
        self.events.append((event, kw))


@pytest.fixture
def log(monkeypatch):
    fake = _Log()
    monkeypatch.setattr(rt, "logger", fake)
    return fake


def test_pipeline_plan_gets_manager_base(log):
    res = rt.compute_role_timeout("pipeline:plan", load_average=1.0, cores=10)
    assert res.role_class == rt.RoleClass.MANAGER
    assert res.base_timeout_s == rt.DEFAULT_CONFIG.manager_base_s
    assert res.effective_timeout_s == 180
    assert log.events == []


def test_unmapped_name_is_logged_with_applied_class(log):
    res = rt.compute_role_timeout("zzz-unknown", load_average=1.0, cores=10)
    assert res.role_class == rt.RoleClass.OTHER
    events = [kw for ev, kw in log.events if ev == rt.UNMAPPED_ROLE_EVENT]
    assert len(events) == 1
    assert events[0]["role"] == "zzz-unknown"
    assert events[0]["applied_role_class"] == "other"


def test_synthetic_load_30_on_10_cores_stretches_and_caps(log):
    res = rt.compute_role_timeout("pipeline:plan", load_average=30.0, cores=10)
    assert res.applied_coefficient == 3.0
    assert res.effective_timeout_s == 540
    capped = rt.compute_role_timeout(
        "pipeline:plan",
        config=rt.RoleTimeoutConfig(max_coefficient=2.0),
        load_average=30.0,
        cores=10,
    )
    assert capped.applied_coefficient == 2.0
    assert capped.effective_timeout_s == 360


def test_unavailable_load_logs_reason_and_uses_base(log, monkeypatch):
    def boom():
        raise OSError("no getloadavg")

    monkeypatch.setattr(rt.os, "getloadavg", boom)
    res = rt.compute_role_timeout("pipeline:plan", cores=10)
    assert res.applied_coefficient == 1.0
    assert res.effective_timeout_s == res.base_timeout_s == 180
    assert res.load_unavailable_reason == rt.LOAD_UNREADABLE_REASON
    events = [kw for ev, kw in log.events if ev == rt.LOAD_UNAVAILABLE_EVENT]
    assert events and events[0]["reason"] == rt.LOAD_UNREADABLE_REASON
