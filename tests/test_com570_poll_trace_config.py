"""COM-570.poll_trace_config: timer-based snapshot, ttl expiry, poll failure."""

import time
import warnings

import pytest

from src import tracing
from src.storage import trace_config as tc


@pytest.fixture(autouse=True)
def _clear_cache():
    tracing._host_trace_cache.clear()
    yield
    tracing._host_trace_cache.clear()


def test_set_trace_applies_after_poll_interval(tmp_path, monkeypatch):
    tc.set_trace(tmp_path, element="COM-1", host="h", level="warn")
    assert tracing.poll_trace_config(tmp_path, "COM-1", "h")["level"] == "warn"
    tc.set_trace(tmp_path, element="COM-1", host="h", level="error")
    assert tracing.poll_trace_config(tmp_path, "COM-1", "h")["level"] == "warn"
    monkeypatch.setattr(tracing, "_TRACE_CONFIG_POLL_INTERVAL_S", 0.0)
    assert tracing.poll_trace_config(tmp_path, "COM-1", "h")["level"] == "error"


def test_expired_entry_stops_applying_before_next_poll(tmp_path):
    tc.set_trace(tmp_path, element="COM-1", host="h", level="debug", ttl=0.05)
    assert tracing.poll_trace_config(tmp_path, "COM-1", "h")["level"] == "debug"
    time.sleep(0.1)
    assert tracing.poll_trace_config(tmp_path, "COM-1", "h")["level"] is None


def test_poll_failure_keeps_snapshot_and_warns(tmp_path, monkeypatch):
    tc.set_trace(tmp_path, element="COM-1", host="h", level="warn")
    tracing.poll_trace_config(tmp_path, "COM-1", "h")
    monkeypatch.setattr(tracing, "_TRACE_CONFIG_POLL_INTERVAL_S", 0.0)

    def boom(*a, **k):
        raise tc.TraceStorageUnavailableError("down")

    monkeypatch.setattr(tc, "get_trace", boom)
    with warnings.catch_warnings(record=True) as w:
        warnings.simplefilter("always")
        assert tracing.poll_trace_config(tmp_path, "COM-1", "h")["level"] == "warn"
    assert w
