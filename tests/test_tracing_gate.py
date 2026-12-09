"""COM-2596 / COM-2627: the armed-point gate and the one-shot observation hook."""

from pathlib import Path

import pytest

from src import tracing
from src.tracing import verifies


@pytest.fixture
def point(monkeypatch):
    """A fresh armed point: (base index, the address)."""
    monkeypatch.setattr(tracing, "_armed_marks", None)
    address = "COM-9992.gate"
    base = tracing._register_point(address)
    yield base, address
    tracing._operation_registry.pop(address, None)


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(tracing, "_status_snapshots", {})
    monkeypatch.setattr(tracing, "_status_snapshots_roots", {str(tmp_path)})
    monkeypatch.setattr(tracing, "_process_project", tmp_path)
    return tmp_path


def _set(root: Path, confirmed=()):
    tracing._status_snapshots[str(root)] = (frozenset(confirmed), {})


@verifies(
    "COM-2627.observe_first_state", note="a live observation disarms; others do not."
)
def test_observe_first_state_live_disarms_other_origins_keep_armed(point):
    base, _ = point
    for origin in ("model_edit", "test_run", "verification_copy"):
        assert tracing.observe_first_state(base + tracing._EMPTY, origin) is True
        assert tracing.read_armed_state(base + tracing._EMPTY) == 1
    assert tracing.observe_first_state(base + tracing._EMPTY, "live") is True
    assert tracing.read_armed_state(base + tracing._EMPTY) == 0
    assert tracing.observe_first_state(base + tracing._EMPTY, "live") is False
    # The other outcomes of the point keep their own bytes.
    assert tracing.read_armed_state(base + tracing._REFUSED) == 1


@verifies(
    "COM-2596.gate_op_events_by_status",
    note="a disarmed state point writes only while its element is not confirmed.",
)
def test_disarmed_state_point_written_only_while_not_confirmed(
    point, root, monkeypatch
):
    base, address = point
    monkeypatch.setenv("SPEC_EDITOR_EVENT_ORIGIN", "live")
    fields = {"element_id": address}

    _set(root, {"COM-9992"})
    assert tracing._observe_state_outcome("refused", fields) is True  # armed: recorded
    assert tracing.read_armed_state(base + tracing._REFUSED) == 0
    assert (
        tracing._observe_state_outcome("refused", fields) is False
    )  # disarmed, confirmed

    _set(root, set())
    assert tracing._observe_state_outcome("refused", fields) is True  # left confirmed
    # An outcome outside a registered point is written as before.
    assert (
        tracing._observe_state_outcome("empty", {"element_id": "COM-9992.other"})
        is True
    )
