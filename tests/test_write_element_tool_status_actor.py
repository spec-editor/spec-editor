"""write_element_tool forwards the validated actor and run_id on status changes."""

import pytest

from src import tracing
from src.agents import tools as agent_tools
from src.agents.tools import set_tool_caller, write_element_tool
from src.config.methodology import load_methodology
from src.journal.context import run_context
from src.storage.filesystem import FilesystemStorage
from src.tracing import implements_module

implements_module("COM-1463")


_METHODOLOGY_YAML = """
name: test
version: "1.0"
aspects:
  - name: modules
    title: Modules
    element_types:
      - name: module
        title: Module
"""


@pytest.fixture
async def bridge(tmp_path, monkeypatch):
    monkeypatch.setattr(tracing, "_process_project", None)
    tracing.bind_from_args_or_env(tmp_path)
    path = tmp_path / "methodology.yaml"
    path.write_text(_METHODOLOGY_YAML, encoding="utf-8")
    storage = FilesystemStorage(tmp_path)
    methodology = load_methodology(path)
    set_tool_caller("operator-session", str(tmp_path))
    created = await write_element_tool(
        storage,
        methodology,
        aspect="modules",
        element_type="module",
        id="MOD-1",
        title="Module",
        intent="create",
    )
    assert created["status"] == "ok", created
    calls: list[dict] = []
    real = storage.write_element

    def spy(element, *args, **kwargs):
        calls.append({"status": element.status.value, **kwargs})
        return real(element, *args, **kwargs)

    storage.write_element = spy
    set_tool_caller("")
    yield storage, methodology, calls
    set_tool_caller("")


async def _set_status(storage, methodology, status, **kw):
    return await write_element_tool(
        storage,
        methodology,
        aspect="modules",
        element_type="module",
        id="MOD-1",
        title="Module",
        status=status,
        intent="update",
        **kw,
    )


async def test_write_element_tool_status_actor_valid_transitions(bridge):
    storage, methodology, calls = bridge
    set_tool_caller("operator-session")
    result = await _set_status(
        storage, methodology, "reviewed", from_actor="human:operator"
    )
    assert result["status"] == "ok", result
    assert calls[-1]["actor"] == "human:operator"

    with run_context(run_id="run-42", agent="agent:coder"):
        result = await _set_status(storage, methodology, "confirmed")
    assert result["status"] == "ok", result
    assert calls[-1]["actor"] == "agent:coder"
    assert calls[-1]["run_id"] == "run-42"


async def test_write_element_tool_status_actor_rejected_claims(bridge):
    storage, methodology, calls = bridge
    for caller, from_actor in (
        ("", "human:operator"),  # unauthenticated
        ("operator-session", "human:owner"),  # impersonates the owner
        ("operator-session", "robot:x"),  # unsupported
    ):
        set_tool_caller(caller)
        n = len(calls)
        result = await _set_status(
            storage, methodology, "reviewed", from_actor=from_actor
        )
        assert result["status"] == "error", result
        assert len(calls) == n
    assert storage.read_element("MOD-1").status.value == "draft"


async def test_write_element_tool_status_actor_ambient_role(bridge):
    storage, methodology, calls = bridge
    set_tool_caller("operator-session")
    with run_context(agent="agent:coder"):
        result = await _set_status(
            storage, methodology, "reviewed", from_actor="human:operator"
        )
    assert result["status"] == "error", result  # cannot override an ambient role
    with run_context(agent="agent:coder"):
        result = await _set_status(storage, methodology, "reviewed")
    assert result["status"] == "ok", result
    assert calls[-1]["actor"] == "agent:coder"
    assert agent_tools.get_tool_caller() == "operator-session"
