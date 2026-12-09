"""Ops KPI provider_transport_failure_rate."""

from types import SimpleNamespace

from src.journal import reader as reader_mod
from src.mcp.kpi import provider_transport_failure_rate
from src.tracing import implements_module

implements_module("COM-1393")


def _patch_events(monkeypatch, events):
    class FakeReader:
        def __init__(self, _path):
            pass

        def iter_events(self, **_kw):
            return iter(events)

    monkeypatch.setattr(reader_mod, "JournalReader", FakeReader)


def _ev(role, transport=True):
    return SimpleNamespace(data={"role": role, "transport": transport})


def test_provider_transport_failure_rate_counts_per_role(monkeypatch):
    _patch_events(monkeypatch, [_ev("analyst")] * 3 + [_ev("coder", False)])
    rate = provider_transport_failure_rate("/p")
    assert rate["analyst"] == 3
    assert rate.get("coder", 0) == 0


def test_provider_transport_failure_rate_no_failures_is_zero(monkeypatch):
    _patch_events(monkeypatch, [])
    assert provider_transport_failure_rate("/p") == {}
