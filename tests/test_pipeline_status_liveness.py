"""The header reads engine and worker liveness independently of registry IDs."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from src.mcp import registry_tools


@pytest.fixture
def status(monkeypatch, tmp_path):
    now = datetime.now(UTC)
    data = {"stats": {}, "events": [], "pause": {}}
    registry = SimpleNamespace(
        config=SimpleNamespace(agents={"qa": SimpleNamespace(role="tester")}),
        resolve_role_llm=lambda role: SimpleNamespace(provider="chatgpt-subscription"),
    )
    monkeypatch.setattr(registry_tools.AgentRegistry, "load", lambda p: registry)
    monkeypatch.setattr(registry_tools, "get_pause_state", lambda p: data["pause"])
    monkeypatch.setattr(
        registry_tools, "get_pause_since", lambda p: {"tester": "2026-10-20T18:00:00Z"}
    )
    monkeypatch.setattr(
        registry_tools,
        "_optional_projection",
        lambda p, key: {"agents": data["stats"]} if key == "agent_stats" else {},
    )
    monkeypatch.setattr(
        registry_tools,
        "_native_policy_read",
        lambda source, selected, mode, p, kinds, **kwargs: [
            e for e in data["events"] if e.kind in kinds
        ],
    )
    monkeypatch.setattr(
        registry_tools,
        "_native_journal_events",
        lambda p, kinds, **kwargs: [e for e in data["events"] if e.kind in kinds],
    )

    def event(kind, seconds=0, role="tester"):
        data["events"].append(
            SimpleNamespace(
                seq=len(data["events"]) + 1,
                kind=kind,
                ts=(now - timedelta(seconds=seconds)).isoformat(),
                payload={"role": role},
            )
        )

    return data, event, lambda: registry_tools.pipeline_status(tmp_path), tmp_path


def test_role_keyed_activity_is_visible_under_agent_id(status):
    data, event, read, _ = status
    data["stats"]["tester"] = {"last_seen_ts": datetime.now(UTC).isoformat()}
    event("engine/heartbeat")
    result = read()
    assert result["engine_running"] is True
    assert result["roles"] == {"qa": "working"}


def test_idle_worker_heartbeat_needs_no_model_call(status):
    _, event, read, _ = status
    event("agent/heartbeat", seconds=30)
    event("engine/heartbeat", seconds=40)
    result = read()
    assert result["engine_running"] is True
    assert result["roles"] == {"qa": "working"}


def test_running_engine_remains_running_when_every_worker_is_idle(status):
    _, event, read, _ = status
    event("engine/heartbeat", seconds=40)
    result = read()
    assert result["engine_running"] is True
    assert result["roles"] == {"qa": "stopped"}


def test_recent_work_does_not_make_a_dead_engine_running(status):
    data, event, read, _ = status
    data["stats"]["tester"] = {"last_seen_ts": datetime.now(UTC).isoformat()}
    event("engine/heartbeat", seconds=301)
    assert read()["engine_running"] is False


def test_role_pause_overrides_a_fresh_heartbeat(status):
    data, event, read, _ = status
    event("engine/heartbeat")
    event("agent/heartbeat")
    data["pause"]["agent:tester"] = True
    result = read()
    assert result["roles"] == {"qa": "stopped"}
    assert result["paused_roles"] == {
        "tester": "the agent pause toggle is on since 2026-10-20T18:00:00Z"
    }
    assert result["engine_running"] is True


def test_missing_execution_loop_still_stops_the_pipeline(status):
    _, event, read, project = status
    event("engine/heartbeat")
    (project / ".spec-editor").mkdir()
    (project / ".spec-editor/loop_down.json").write_text('{"pid": 123}')
    assert read()["engine_running"] is False
