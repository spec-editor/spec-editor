"""COM-1463: the public write_element bridge forwards the validated actor."""

import pytest

import src.storage.filesystem as fs_module
from src import tracing
from src.agents.tools import build_all_handlers, set_tool_caller
from src.config._data_path import data_path
from src.config.methodology import load_methodology
from src.journal.context import run_context
from src.storage.filesystem import FilesystemStorage
from src.storage.models import Element, ElementStatus
from src.tracing import implements_module
from tests._methodology_fixture import SAMPLE_METHODOLOGY_PATH

implements_module("COM-1463")


@pytest.fixture
def bridge(tmp_path, monkeypatch):
    monkeypatch.setattr(tracing, "_process_project", tmp_path.resolve())
    (tmp_path / "aspects").mkdir()
    storage = FilesystemStorage(tmp_path)
    calls: list[dict] = []
    monkeypatch.setattr(
        fs_module,
        "_emit_event",
        lambda kind, payload, **kw: (
            calls.append(payload) if kind == "status/transition" else None
        ),
    )
    methodology = load_methodology(SAMPLE_METHODOLOGY_PATH)
    handlers = build_all_handlers(storage, methodology)
    storage.write_element(
        Element(
            id="MOD-001",
            aspect="modules",
            element_type="module",
            title="MOD-001",
            status=ElementStatus.REVIEWED,
        )
    )
    set_tool_caller("owner")
    yield storage, handlers["write_element"], calls
    set_tool_caller("")


async def test_write_element_tool_status_actor_valid_transitions(bridge):
    storage, write, calls = bridge
    before = storage.read_element("MOD-001").attributes
    for target in ("confirmed", "blocked"):
        with run_context(run_id="r-op"):
            r = await write(
                id="MOD-001",
                status=target,
                intent="update",
                from_actor="human:operator",
            )
        assert r["status"] == "ok", r
        assert storage.read_element("MOD-001").status == ElementStatus(target)
        assert calls[-1]["by"] == "human:operator"
        assert calls[-1].get("run_id") == "r-op", calls[-1]
    assert storage.read_element("MOD-001").attributes == before


async def test_write_element_tool_status_actor_ambient_role_kept(bridge):
    storage, write, calls = bridge
    with run_context(agent="agent:analyst", run_id="r1"):
        r = await write(id="MOD-001", status="confirmed", intent="update")
    assert r["status"] == "ok", r
    assert calls[-1]["by"] == "agent:analyst"


@pytest.mark.parametrize("claim", ["human:owner", "human:bogus", "agent:analyst"])
async def test_write_element_tool_status_actor_rejected_bad_claims_refused(
    bridge, claim
):
    storage, write, calls = bridge
    r = await write(id="MOD-001", status="confirmed", intent="update", from_actor=claim)
    assert r["status"] == "error"
    assert storage.read_element("MOD-001").status == ElementStatus.REVIEWED
    assert calls == []


async def test_write_element_tool_status_actor_rejected_unauthenticated_refused(bridge):
    storage, write, calls = bridge
    set_tool_caller("")
    r = await write(
        id="MOD-001", status="confirmed", intent="update", from_actor="human:operator"
    )
    assert r["status"] == "error"
    assert calls == []


async def test_write_element_tool_status_actor_ambient_role_cannot_claim_operator(
    bridge,
):
    storage, write, calls = bridge
    with run_context(agent="agent:analyst", run_id="r1"):
        r = await write(
            id="MOD-001",
            status="confirmed",
            intent="update",
            from_actor="human:operator",
        )
    assert r["status"] == "error"
    assert calls == []


async def test_write_element_tool_status_actor_rejected_missing_actor_refused(bridge):
    storage, write, calls = bridge
    r = await write(id="MOD-001", status="confirmed", intent="update")
    assert r["status"] == "error"
    assert r["error_type"] == "StatusChangeActorMissingError"
    assert calls == []


async def test_write_element_tool_status_actor_rejected_invalid_transition_rejected(
    bridge,
):
    storage, write, calls = bridge
    r = await write(
        id="MOD-001", status="nonsense", intent="update", from_actor="human:operator"
    )
    assert r["status"] == "error"
    assert storage.read_element("MOD-001").status == ElementStatus.REVIEWED
