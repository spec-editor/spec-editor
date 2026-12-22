"""Tests for the registry-backed MCP tools: registry_get, agent_health
(src/mcp/registry_tools.py, wired into src/mcp/server.py).
"""

from __future__ import annotations

import json
import shutil
from datetime import UTC
from pathlib import Path

import pytest

from src.mcp.server import MCPHandler
from src.tracing import verifies

# ======================================================================
# Helpers
# ======================================================================

_EXAMPLE_AGENTS_YAML = (
    Path(__file__).resolve().parent.parent / "data" / "agents.example.yaml"
)


def _make_project(tmp_path: Path) -> None:
    """Minimal project: just enough methodology.yaml for MCPHandler to load."""
    (tmp_path / "methodology.yaml").write_text(
        """name: test
version: '1.0'
aspects:
  - name: modules
    title: Modules
    element_types:
      - name: module
        title: Module
""",
        encoding="utf-8",
    )
    (tmp_path / "source").mkdir(exist_ok=True)


def _install_example_agents_yaml(tmp_path: Path) -> None:
    """Copy data/agents.example.yaml verbatim as <tmp_path>/agents.yaml.

    That fixture defines 6 agents (project-mgr, coder-1, coder-2, qa-1,
    devops, sre), 3 llm_profiles (reasoning, cheap, claude_code_reasoning — the
    last one unused by any agent here, just a documented example), and a
    delegation policy where project-mgr may delegate to coder-*/qa-*/devops
    and coder-1 may delegate to qa-*.
    """
    shutil.copyfile(_EXAMPLE_AGENTS_YAML, tmp_path / "agents.yaml")


def _call(handler: MCPHandler, name: str, arguments: dict) -> dict:
    result = handler.handle_request(
        "tools/call", {"name": name, "arguments": arguments}
    )
    assert "isError" not in result, result
    return json.loads(result["content"][0]["text"])


# ======================================================================
# Tool registration: RO + RW mode
# ======================================================================


class TestToolRegistration:
    def test_tools_listed_in_ro_mode(self, tmp_path: Path) -> None:
        _make_project(tmp_path)
        handler = MCPHandler(project_path=tmp_path, writable=False)
        result = handler.handle_request("tools/list")
        names = {t["name"] for t in result["tools"]}
        assert {"registry_get", "agent_health"} <= names
        assert "write_element" not in names

    def test_tools_listed_in_rw_mode(self, tmp_path: Path) -> None:
        _make_project(tmp_path)
        handler = MCPHandler(project_path=tmp_path, writable=True)
        result = handler.handle_request("tools/list")
        names = {t["name"] for t in result["tools"]}
        assert {"registry_get", "agent_health"} <= names


# ======================================================================
# registry_get
# ======================================================================


class TestRegistryGet:
    def test_default_source_when_no_agents_yaml(self, tmp_path: Path) -> None:
        _make_project(tmp_path)
        handler = MCPHandler(project_path=tmp_path, writable=False)
        data = _call(handler, "registry_get", {"project_path": str(tmp_path)})
        assert data["source"] == "default"
        # Hardcoded defaults still come back in the expected shape.
        assert len(data["agents"]) > 0
        assert data["llm_profiles"] == {}

    def test_v2_shapes_and_delegation_edges(self, tmp_path: Path) -> None:
        _make_project(tmp_path)
        _install_example_agents_yaml(tmp_path)
        handler = MCPHandler(project_path=tmp_path, writable=False)
        data = _call(handler, "registry_get", {"project_path": str(tmp_path)})

        assert data["source"] == "v2"
        assert len(data["agents"]) == 6
        # 3rd profile ("claude_code_reasoning") is a documented example not
        # referenced by any agent above — see _install_example_agents_yaml.
        assert len(data["llm_profiles"]) == 3
        assert data["llm_profiles"]["claude_code_reasoning"]["chain"][0] == {
            "provider": "claude-code",
            "model": "opus",
        }

        agents_by_key = {a["key"]: a for a in data["agents"]}
        assert set(agents_by_key) == {
            "project-mgr",
            "coder-1",
            "coder-2",
            "qa-1",
            "devops",
            "sre",
        }

        # Team shape.
        assert len(data["teams"]) == 1
        team = data["teams"][0]
        assert team["key"] == "project"
        assert team["agents"] == ["project-mgr", "coder-1", "coder-2", "qa-1", "devops"]

        # Agent shape: llm_profile-resolved agent has llm == None (no direct
        # per-agent llm route — only a profile reference).
        coder1 = agents_by_key["coder-1"]
        assert coder1["role"] == "coding"
        assert coder1["llm_profile"] == "reasoning"
        assert coder1["llm"] is None
        assert coder1["budget"] == {"calls": 200, "cost_usd": 5.0, "time_min": 30}
        assert coder1["memory"] == {
            "personal": True,
            "customer": "read",
            "episodic": True,
        }
        assert coder1["delegation"] == {
            "may_delegate_to": ["qa-*"],
            "max_depth": 1,
            "max_children": 2,
        }
        assert coder1["gates"] == []
        assert coder1["paused"] is False

        # llm_profiles shape.
        reasoning = data["llm_profiles"]["reasoning"]
        assert reasoning["chain"] == [
            {"provider": "deepseek", "model": "deepseek/deepseek-reasoner"},
            {"provider": "openai", "model": "gpt-5"},
        ]
        assert reasoning["suspension"] == {
            "enabled": True,
            "failures": 3,
            "window_s": 300,
            "suspend_s": 300,
            "first_output_s": 600,
        }
        cheap = data["llm_profiles"]["cheap"]
        assert cheap["chain"] == [
            {"provider": "deepseek", "model": "deepseek/deepseek-chat"},
        ]

        # Delegation edges: project-mgr -> {coder-1, coder-2, qa-1, devops},
        # coder-1 -> qa-1. No self-edges anywhere.
        edges = {(e["from"], e["to"]) for e in data["delegation_edges"]}
        assert ("project-mgr", "coder-1") in edges
        assert ("project-mgr", "coder-2") in edges
        assert ("project-mgr", "qa-1") in edges
        assert ("project-mgr", "devops") in edges
        assert ("coder-1", "qa-1") in edges
        assert all(frm != to for frm, to in edges)
        assert len(edges) == 5

    def test_default_agents_have_no_roles_and_source_default(
        self, tmp_path: Path
    ) -> None:
        _make_project(tmp_path)
        handler = MCPHandler(project_path=tmp_path, writable=False)
        data = _call(handler, "registry_get", {"project_path": str(tmp_path)})
        assert data["roles"] == []
        for agent in data["agents"]:
            assert agent["source"] == "default"
            assert agent["role_ref"] is None

    def test_roles_shape_and_agent_source_role_ref(self, tmp_path: Path) -> None:
        (tmp_path / "methodology.yaml").write_text(
            """name: test
version: '1.0'
aspects:
  - name: modules
    title: Modules
    element_types:
      - name: module
        title: Module
roles:
  - name: coding
    title: Developer
    skills: [coding_agent]
    aspects: [modules]
""",
            encoding="utf-8",
        )
        (tmp_path / "source").mkdir(exist_ok=True)
        _install_example_agents_yaml(tmp_path)
        handler = MCPHandler(project_path=tmp_path, writable=False)
        data = _call(handler, "registry_get", {"project_path": str(tmp_path)})

        roles_by_name = {r["name"]: r for r in data["roles"]}
        assert roles_by_name["coding"]["source"] == "methodology"
        assert roles_by_name["coding"]["skills"] == ["coding_agent"]
        assert roles_by_name["coding"]["aspects"] == ["modules"]

        agents_by_key = {a["key"]: a for a in data["agents"]}
        for agent in agents_by_key.values():
            assert "source" in agent
            assert "role_ref" in agent
        # coder-1/coder-2 declare role: coding, which matches the
        # methodology role name -> role_ref auto-inferred.
        assert agents_by_key["coder-1"]["role_ref"] == "coding"
        assert agents_by_key["coder-1"]["source"] == "yaml"
        # project-mgr's role ("project-manager") matches no role -> None.
        assert agents_by_key["project-mgr"]["role_ref"] is None

    def test_composed_agents_carry_their_provenance(self, tmp_path: Path) -> None:
        """WID-035: an agent from agents.composed.yaml comes back next to the
        regular ones, marked composed, naming the role it was instantiated
        from and the task it was assembled for.
        """
        _make_project(tmp_path)
        _install_example_agents_yaml(tmp_path)
        (tmp_path / "agents.composed.yaml").write_text(
            """agents:
  developer-1:
    name: Developer
    role: developer
    role_ref: developer
    skills: [coding_agent]
    composed_for: project-mgr
    for_tasks: [T2]
    task_title: Implement the importer
""",
            encoding="utf-8",
        )
        handler = MCPHandler(project_path=tmp_path, writable=False)
        data = _call(handler, "registry_get", {"project_path": str(tmp_path)})

        agents_by_key = {a["key"]: a for a in data["agents"]}
        composed = agents_by_key["developer-1"]
        assert composed["source"] == "composed"
        assert composed["composed"] is True
        assert composed["source_role"] == "developer"
        assert composed["task"] == {"id": "T2", "title": "Implement the importer"}

        # A regular agent stays unmarked, with no provenance to show.
        assert agents_by_key["coder-1"]["composed"] is False
        assert agents_by_key["coder-1"]["source_role"] is None
        assert agents_by_key["coder-1"]["task"] is None

    @verifies("WID-112")
    @verifies("COM-082")
    def test_timeline_fields_expose_active_composed_provenance(
        self, tmp_path: Path
    ) -> None:
        _make_project(tmp_path)
        _install_example_agents_yaml(tmp_path)
        (tmp_path / "agents.composed.yaml").write_text(
            """agents:
  devops-1:
    name: DevOps 1
    role: devops
    skills: [devops]
    composed_for: project-mgr
    for_tasks: [T5]
  retired-1:
    name: Retired 1
    role: devops
    composed_for: project-mgr
    archived: true
""",
            encoding="utf-8",
        )
        handler = MCPHandler(project_path=tmp_path, writable=False)
        data = _call(
            handler,
            "registry_get",
            {"project_path": str(tmp_path), "fields": "timeline"},
        )

        agents_by_key = {a["key"]: a for a in data["agents"]}
        assert "retired-1" not in agents_by_key

        plain = agents_by_key["devops"]
        assert plain["role"] == "devops"
        assert plain["composed"] is False
        assert plain["source_role"] is None

        composed = agents_by_key["devops-1"]
        assert composed["role"] == "devops"
        assert composed["composed"] is True
        assert composed["source_role"] == "devops"


# ======================================================================
# agent_health
# ======================================================================


class TestAgentHealth:
    """The ratios/health-level-from-real-events case is covered by the
    plugin's own test suite (agent_stats is plugin-owned) — this one
    needs no agent_stats content (zero events -> zero counters -> "ok"
    trivially), so it stays."""

    def test_default_registry_has_no_suspended_routes_and_is_ok(
        self, tmp_path: Path
    ) -> None:
        _make_project(tmp_path)
        handler = MCPHandler(project_path=tmp_path, writable=False)
        data = _call(handler, "agent_health", {"project_path": str(tmp_path)})
        assert data["agents"]
        for info in data["agents"].values():
            assert info["suspended_routes"] == []
            assert info["last_profile_decision"] is None
            assert info["health"] == "ok"
        assert "generated_at" in data

    @verifies("COM-949")
    def test_agent_health_host_load_shown_only_above_core_count(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """"""
        from src.mcp import registry_tools

        _make_project(tmp_path)
        monkeypatch.setattr(registry_tools.os, "cpu_count", lambda: 4)
        monkeypatch.setattr(
            registry_tools,
            "_top_process",
            lambda: {"pid": 1, "cpu_percent": 99.0, "command": "hog"},
        )
        monkeypatch.setattr(registry_tools.os, "getloadavg", lambda: (8.0, 8.0, 8.0))
        busy = registry_tools.agent_health(tmp_path)
        assert busy["host_load"]["cpu_percent"] == 200.0
        assert busy["host_load"]["top_process"]["command"] == "hog"

        monkeypatch.setattr(registry_tools.os, "getloadavg", lambda: (1.0, 1.0, 1.0))
        idle = registry_tools.agent_health(tmp_path)
        assert "host_load" not in idle


def test_agent_health_dropped_events_last_hour(tmp_path, monkeypatch):
    """agent_health reports dropped records of the last hour; older ones and none count 0."""
    import os
    import time

    from src.journal import store
    from src.mcp import registry_tools

    monkeypatch.setattr(store, "_dropped_ts", [])
    monkeypatch.setattr(store, "_dropped_kinds", set())
    assert (
        registry_tools.agent_health(tmp_path)["dropped_log_records_last_hour"][
            str(os.getpid())
        ]
        == 0
    )
    store.record_dropped_event("bad_kind", ValueError("x"))
    store._dropped_ts.append(time.time() - 7200)
    assert (
        registry_tools.agent_health(tmp_path)["dropped_log_records_last_hour"][
            str(os.getpid())
        ]
        == 1
    )


@verifies("COM-955")
def test_agent_health_dropped_log_records_journal_writer_killed(tmp_path, monkeypatch):
    """A dead journal writer makes journal emits fail; agent_health names the process and count."""
    import os

    import src.journal
    from src.journal import context, store
    from src.mcp import registry_tools

    monkeypatch.setattr(store, "_dropped_ts", [])
    monkeypatch.setattr(store, "_dropped_kinds", set())
    monkeypatch.setattr(store, "_error_reported", True)

    class _DeadWriter:
        def append(self, *args, **kwargs):
            raise OSError("journal writer killed")

    monkeypatch.setattr(src.journal, "get_journal", lambda *_a, **_k: _DeadWriter())
    for _ in range(3):
        assert context.emit("agent/heartbeat", {}, project_path=str(tmp_path)) is None

    dropped = registry_tools.agent_health(tmp_path)["dropped_log_records_last_hour"]
    assert dropped == {str(os.getpid()): 3}


@verifies("COM-955")
def test_agent_health_journal_drop_incident_inputs_name_process_and_kinds(
    tmp_path, monkeypatch
):
    """The counters the SRC-128 incident reads: process count and dropped kinds, journal_emit_failed included."""
    import os
    from datetime import datetime

    import src.journal
    from src.journal import context, store
    from src.mcp import registry_tools

    monkeypatch.setattr(store, "_dropped_ts", [])
    monkeypatch.setattr(store, "_dropped_kinds", set())
    monkeypatch.setattr(store, "_error_reported", True)

    class _DeadWriter:
        def append(self, *args, **kwargs):
            raise OSError("journal writer killed")

    monkeypatch.setattr(src.journal, "get_journal", lambda *_a, **_k: _DeadWriter())
    for _ in range(10):
        context.emit("agent/heartbeat", {}, project_path=str(tmp_path))

    pid = str(os.getpid())
    assert (
        registry_tools.agent_health(tmp_path)["dropped_log_records_last_hour"][pid]
        == 10
    )
    kinds = registry_tools.dropped_log_kinds_by_process(tmp_path, datetime.now(UTC))
    assert "journal_emit_failed" in kinds[pid]


@verifies("COM-1010")
def test_agent_health_shows_disk_git_objects_and_largest_log_roots(
    tmp_path, monkeypatch
):
    """agent_health answers the free disk space, the .git/objects size and the three
    largest log roots. A second call walks no log file; held sizes are measured
    again over time, and no call waits for that measurement."""
    import os
    import threading
    from types import SimpleNamespace

    from src.agents import registry as agents_registry
    from src.mcp import registry_tools

    # The role-skill catalog check needs the skills plugin; it is not what this test is about.
    monkeypatch.setattr(agents_registry, "validate_role_skills", lambda *a, **k: None)
    for name, size in (("llm-runs", 5000), ("ops", 3000), ("x", 2000), ("tiny", 10)):
        (tmp_path / "logs" / name).mkdir(parents=True)
        (tmp_path / "logs" / name / "f.fixture").write_bytes(b"x" * size)
    real_cached_events = registry_tools._native_journal_events
    sample = SimpleNamespace(
        payload={"objects_bytes": 123456, "garbage": 0}, ts="2026-10-08T12:00:00Z"
    )
    monkeypatch.setattr(
        registry_tools,
        "_native_journal_events",
        lambda path, kinds: (
            [sample]
            if kinds == ("ops/git-objects",)
            else real_cached_events(path, kinds)
        ),
    )
    real_disk_usage = shutil.disk_usage

    def project_disk_usage(path):
        if Path(path) == tmp_path:
            return SimpleNamespace(total=10**12, used=0, free=987_654_321)
        return real_disk_usage(path)

    monkeypatch.setattr(shutil, "disk_usage", project_disk_usage)
    measured: list[tuple[str, int]] = []  # (log root, measuring thread)
    real_lstat = os.lstat

    def counting_lstat(path, *args, **kwargs):
        name = os.fspath(path)
        if isinstance(name, str) and name.endswith(".fixture"):
            measured.append((Path(name).parent.name, threading.get_ident()))
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", counting_lstat)
    every_root = ["llm-runs", "ops", "tiny", "x"]

    def check_answer(llm_runs: int) -> None:
        health = registry_tools.agent_health(tmp_path)
        assert health["disk_free_bytes"] == 987_654_321
        assert health["git_objects"]["objects_bytes"] == 123456
        assert health["largest_log_roots"] == [
            {"path": "logs/llm-runs", "size_bytes": llm_runs},
            {"path": "logs/ops", "size_bytes": 3000},
            {"path": "logs/x", "size_bytes": 2000},
        ]

    # Two calls in a row walk the log tree once (A1).
    check_answer(5000)
    assert sorted(root for root, _ in measured) == every_root
    check_answer(5000)
    assert sorted(root for root, _ in measured) == every_root

    # The held sizes get old: the call answers them while the new measurement,
    # held back here, runs in another thread.
    (tmp_path / "logs" / "llm-runs" / "f.fixture").write_bytes(b"x" * 6000)
    release = threading.Event()
    walks: list[threading.Thread] = []
    real_measure = registry_tools._largest_log_roots

    def held_back_measure(project):
        walks.append(threading.current_thread())
        assert release.wait(30)
        return real_measure(project)

    monkeypatch.setattr(registry_tools, "_largest_log_roots", held_back_measure)
    clock = registry_tools.time
    ahead = registry_tools.LOG_ROOTS_REFRESH_S + 1
    monkeypatch.setattr(
        registry_tools,
        "time",
        SimpleNamespace(monotonic=lambda: clock.monotonic() + ahead),
    )
    measured.clear()
    try:
        check_answer(5000)
        check_answer(5000)
        assert measured == []
        assert not release.is_set()
    finally:
        release.set()
    for thread in threading.enumerate():
        if thread.name == "log-roots-refresh":
            thread.join(30)

    # One new measurement ran, outside the calls, and the next call shows it.
    assert len(walks) == 1 and walks[0] is not threading.current_thread()
    assert sorted(root for root, _ in measured) == every_root
    assert threading.get_ident() not in {ident for _, ident in measured}
    check_answer(6000)
    assert len(walks) == 1


@verifies("COM-1021")
def test_agent_health_blue_revision_age_warns_above_12h(tmp_path, monkeypatch):
    """agent_health answers the blue revision's age; above 12 h it carries a warning."""
    from datetime import UTC, datetime, timedelta
    from types import SimpleNamespace

    from src.agents import registry as agents_registry
    from src.mcp import registry_tools

    # The role-skill catalog check needs the skills plugin; it is not what this test is about.
    monkeypatch.setattr(agents_registry, "validate_role_skills", lambda *a, **k: None)
    real_cached_events = registry_tools._native_journal_events
    promoted: list = []
    monkeypatch.setattr(
        registry_tools,
        "_native_journal_events",
        lambda path, kinds: (
            list(promoted)
            if kinds == ("delivery/blue-revision-promoted",)
            else real_cached_events(path, kinds)
        ),
    )

    never = registry_tools.agent_health(tmp_path)
    assert never["blue_revision"] == {
        "revision": None,
        "promoted_at": None,
        "age_hours": None,
        "last_failure": None,
    }
    assert "warnings" not in never

    def _promote(hours_ago: float) -> None:
        at = (datetime.now(UTC) - timedelta(hours=hours_ago)).isoformat()
        promoted[:] = [
            SimpleNamespace(payload={"to_revision": "rev-1", "at": at}, ts=at)
        ]

    _promote(2)
    fresh = registry_tools.agent_health(tmp_path)
    assert fresh["blue_revision"]["revision"] == "rev-1"
    assert 1.9 < fresh["blue_revision"]["age_hours"] < 2.1
    assert "warnings" not in fresh

    _promote(13)
    stale = registry_tools.agent_health(tmp_path)
    assert stale["blue_revision"]["age_hours"] > 12
    assert any("blue revision" in w for w in stale["warnings"])


@verifies("COM-1037")
def test_agent_health_last_promotion_failure_from_newest_event(tmp_path, monkeypatch):
    """agent_health reports the newest blue-promotion-failed event next to the blue revision age."""
    from datetime import UTC, datetime, timedelta
    from types import SimpleNamespace

    from src.agents import registry as agents_registry
    from src.mcp import registry_tools

    # The role-skill catalog check needs the skills plugin; it is not what this test is about.
    monkeypatch.setattr(agents_registry, "validate_role_skills", lambda *a, **k: None)
    real_cached_events = registry_tools._native_journal_events
    at = (datetime.now(UTC) - timedelta(hours=2)).isoformat()
    journal: dict[tuple, list] = {
        ("delivery/blue-revision-promoted",): [
            SimpleNamespace(payload={"to_revision": "rev-1", "at": at}, ts=at)
        ],
        ("delivery/blue-promotion-failed",): [],
    }
    monkeypatch.setattr(
        registry_tools,
        "_native_journal_events",
        lambda path, kinds: (
            list(journal[kinds])
            if kinds in journal
            else real_cached_events(path, kinds)
        ),
    )

    assert (
        registry_tools.agent_health(tmp_path)["blue_revision"]["last_failure"] is None
    )

    journal[("delivery/blue-promotion-failed",)] = [
        SimpleNamespace(
            payload={"reason": "tests-failed", "revision": "rev-2", "detail": "old"},
            ts="2026-10-10T10:00:00+00:00",
        ),
        SimpleNamespace(
            payload={
                "reason": "config-probe-failed",
                "revision": "rev-3",
                "detail": "bad yaml",
            },
            ts="2026-10-10T11:00:00+00:00",
        ),
    ]
    blue = registry_tools.agent_health(tmp_path)["blue_revision"]
    assert blue["last_failure"] == {
        "at": "2026-10-10T11:00:00+00:00",
        "reason": "config-probe-failed",
        "revision": "rev-3",
        "detail": "bad yaml",
    }
    # Next to the blue revision age of COM-1021.
    assert blue["revision"] == "rev-1"
    assert 1.9 < blue["age_hours"] < 2.1


@verifies("REQ-113")
def test_agent_health_host_liveness(tmp_path, monkeypatch):
    """Each HOST-* lists ports, revision and separate base_url/mcp_url probes."""
    from types import SimpleNamespace

    from src.mcp import registry_tools
    from src.storage import filesystem

    attrs = {
        "base_url": "http://h/ui",
        "mcp_url": "http://h/mcp",
        "ui_port": 3000,
        "mcp_port": 8000,
        "current_revision": "r7",
    }
    elems = [
        SimpleNamespace(id="HOST-1", element_type="host", attributes=attrs),
        SimpleNamespace(id="REQ-1", element_type="requirement", attributes={}),
    ]
    monkeypatch.setattr(filesystem.FilesystemStorage, "list_all", lambda self: elems)
    monkeypatch.setattr(
        registry_tools,
        "_probe_url",
        lambda url: {
            "url": url,
            "ok": url.endswith("/ui"),
            "status": None,
            "error": None,
        },
    )
    (host,) = registry_tools._hosts_health(tmp_path)
    assert (host["ui_port"], host["mcp_port"], host["current_revision"]) == (
        3000,
        8000,
        "r7",
    )
    assert host["base_url_probe"]["ok"] and not host["mcp_url_probe"]["ok"]
    assert host["live"] is False
    assert host["failing_urls"] == ["http://h/mcp"]


# ======================================================================
# agent_health: worker permit view (COM-1057)
# ======================================================================


@verifies("COM-1057")
class TestAgentHealthWorkerPermits:
    """"""

    @staticmethod
    def _run(tmp_path: Path, monkeypatch, n: int):
        from datetime import UTC, datetime

        from src.mcp import registry_tools

        emitted: list = []
        from src.journal.writer import JournalWriter

        writer = JournalWriter(tmp_path)
        for _ in range(n):
            writer.append("worker/permit-timeout", {"held": False})
        monkeypatch.setattr(
            "src.journal.context.emit", lambda *a, **k: emitted.append(a)
        )
        view = registry_tools._worker_permits_view(tmp_path, datetime.now(UTC))
        return view, emitted

    def test_agent_health_worker_permit_more_than_20_timeouts_raise_incident(
        self, tmp_path, monkeypatch
    ):
        view, emitted = self._run(tmp_path, monkeypatch, 21)
        assert view["timeouts_per_minute"] == 21
        assert view["incident"] is True
        assert emitted and emitted[0][0] == "ops/incident"

    def test_agent_health_worker_permit_20_timeouts_raise_no_incident(
        self, tmp_path, monkeypatch
    ):
        view, emitted = self._run(tmp_path, monkeypatch, 20)
        assert view["timeouts_per_minute"] == 20
        assert view["incident"] is False
        assert emitted == []

    def test_agent_health_worker_permit_shows_each_holder(self, tmp_path, monkeypatch):
        import src.task_data.worker_permit as permit

        monkeypatch.setattr(permit, "journal_emit", lambda *a, **k: None)
        pool = permit.WorkerPermitPool(2)
        monkeypatch.setattr(permit, "_default_pool", pool)
        outcome = pool.acquire_start(
            role="analyst-manager", unit_id="analyze-source:SRC-1", max_wait_seconds=1
        )
        view, _ = self._run(tmp_path, monkeypatch, 0)
        (holder,) = view["holders"]
        assert holder["role"] == "analyst-manager"
        assert holder["unit_id"] == "analyze-source:SRC-1"
        assert holder["held_since"]
        pool.release_end(outcome)
        view, _ = self._run(tmp_path, monkeypatch, 0)
        assert view["holders"] == []


@verifies(
    "COM-1057",
    note="permit_timeouts_per_hour per role, 0 for a quiet role.; the merged journal reader orders complete rows by seq.",
)
def test_agent_health_worker_permit_kpi_per_role_zero_when_none(tmp_path, monkeypatch):
    """"""
    from types import SimpleNamespace

    from src.journal import store

    monkeypatch.setattr(
        "src.agents.registry.AgentRegistry.load",
        lambda *a, **k: SimpleNamespace(
            list_roles=lambda: [SimpleNamespace(name="a"), SimpleNamespace(name="b")]
        ),
    )
    monkeypatch.setattr(
        store,
        "load_events",
        lambda *a, **k: [
            {"seq": 1, "payload": {"role": "a"}},
            {"seq": 2, "payload": {"role": "a"}},
        ],
    )
    assert store.permit_timeouts_per_hour(tmp_path) == {"a": 2, "b": 0}


@verifies("COM-1063", note="agent_health shows the op-event rate of the last minute.")
def test_agent_health_op_event_rate_shown(tmp_path):
    """"""
    from src.journal import store
    from src.mcp import registry_tools

    # The rate counts every stored op event. This process's own traced
    # operations are recorded in its bound project (tmp_path), so rate another
    # project, whose store holds only the seeded rows.
    rated = tmp_path / "rated"
    rated.mkdir()
    record = {
        "element_id": "MOD-004",
        "operation": "op",
        "event": "e/e",
        "level": "info",
        "message": "m",
    }
    store.append_op_events(rated, [dict(record) for _ in range(7)])
    store.append_op_event(rated, {**record, "ts": "2020-01-01T00:00:00+00:00"})
    storage = registry_tools.agent_health(rated)["storage"]
    assert storage["op_events_per_minute"] == 7
    assert storage["incidents"] == []


@verifies("COM-1063", note="agent_health shows the WAL size of the event")
def test_agent_health_wal_size_incident_above_256_mb(tmp_path):
    """
    stores; a WAL above 256 MB raises an incident."""
    from src import tracing
    from src.journal import store
    from src.mcp import registry_tools

    (tmp_path / "project.yaml").write_text("key: t\nname: t\n")
    wal = store.op_db_path(tmp_path).with_name("op_events.db-wal")
    wal.parent.mkdir(parents=True, exist_ok=True)
    with wal.open("wb") as fh:
        fh.truncate(256 * 1024 * 1024)
    storage = registry_tools.agent_health(tmp_path)["storage"]
    assert storage["wal_bytes"] == {"journal": 0, "op_events": 256 * 1024 * 1024}
    assert storage["incidents"] == []

    tracing._op_event_queue.join()
    with wal.open("wb") as fh:
        fh.truncate(256 * 1024 * 1024 + 1)
    assert registry_tools.agent_health(tmp_path)["storage"]["incidents"] == ["wal-size"]
    incidents = [e for e in store.load_events(tmp_path) if e.kind == "ops/incident"]
    assert [e.payload["cause_key"] for e in incidents] == ["wal-size"]


@verifies("COM-1063", note="after a lock wait and spilled events agent_health shows")
def test_agent_health_journal_lock_waits_and_spills_last_hour(tmp_path, monkeypatch):
    """
    their counts for the last hour, and an Ops tick records them as KPI values."""
    import sqlite3
    import threading
    import time

    from src.journal import store
    from src.journal.models import JournalEvent, now_ts
    from src.mcp import registry_tools

    monkeypatch.setattr(store, "_lock_wait_ts", [])
    monkeypatch.setattr(store, "_spilled_ts", [])
    monkeypatch.setattr(store, "_dropped_ts", [])
    from src import tracing

    monkeypatch.setattr(tracing, "_process_project", tmp_path.resolve())
    store.connect(tmp_path)
    holder = sqlite3.connect(
        store.db_path(tmp_path), isolation_level=None, check_same_thread=False
    )
    holder.execute("BEGIN IMMEDIATE")
    threading.Timer(0.3, lambda: holder.execute("COMMIT")).start()
    store.append_event(tmp_path, JournalEvent(seq=1, ts=now_ts(), kind="test/locked"))
    for _ in range(2):
        store.spill_event(
            tmp_path, JournalEvent(seq=1, ts=now_ts(), kind="test/spilled")
        )
    holder.close()

    storage = registry_tools.agent_health(tmp_path)["storage"]
    assert storage["journal_last_hour"] == {"lock_waits": 1, "spilled": 2, "dropped": 0}
    store._lock_wait_ts[0] = time.time() - 3601  # older than an hour: no longer counted
    assert (
        registry_tools.agent_health(tmp_path)["storage"]["journal_last_hour"][
            "lock_waits"
        ]
        == 0
    )

    values = store.record_journal_kpis(tmp_path)  # what the Ops tick calls
    assert {
        k: values[k]
        for k in (
            "journal_lock_waits_per_hour",
            "journal_spilled_per_hour",
            "journal_dropped_per_hour",
        )
    } == {
        "journal_lock_waits_per_hour": 0,
        "journal_spilled_per_hour": 2,
        "journal_dropped_per_hour": 0,
    }
    kpis = [e for e in store.load_events(tmp_path) if e.kind == "ops/journal-kpis"]
    assert kpis and kpis[-1].payload["journal_spilled_per_hour"] == 2


@verifies("COM-1063", note="agent_health shows the journal write latency; a")
def test_agent_health_journal_write_latency_stall_incident(tmp_path, monkeypatch):
    """
    journal write stalled above 60 s raises an incident."""
    import time

    from src.journal import store
    from src.mcp import registry_tools

    (tmp_path / "project.yaml").write_text("key: t\nname: t\n")
    monkeypatch.setattr(store, "_write_samples", [(time.monotonic(), 0.25)])
    monkeypatch.setattr(store, "_write_started", [0.0])
    storage = registry_tools.agent_health(tmp_path)["storage"]
    assert storage["journal_write_latency_s"]["last_s"] == 0.25
    assert storage["journal_write_latency_s"]["max_s"] == 0.25
    assert storage["incidents"] == []

    store._write_started[0] = time.monotonic() - 61.0
    storage = registry_tools.agent_health(tmp_path)["storage"]
    assert storage["journal_write_latency_s"]["in_flight_s"] > 60.0
    assert storage["incidents"] == ["journal-write-stall"]
    incidents = [e for e in store.load_events(tmp_path) if e.kind == "ops/incident"]
    assert [e.payload["cause_key"] for e in incidents] == ["journal-write-stall"]


@verifies("COM-2876")
def test_agent_health_op_rate_uses_index(tmp_path, monkeypatch):
    import sqlite3
    from contextlib import closing
    from datetime import datetime, timedelta

    from src import tracing
    from src.journal import store
    from src.mcp import registry_tools
    from src.runtime_stores import OP_STORE_VERSION

    # This process's own op events go elsewhere, so only the seeded rows count.
    monkeypatch.setattr(tracing, "_process_project", (tmp_path / "own").resolve())
    rated = tmp_path / "rated"
    path = store.op_db_path(rated)
    path.parent.mkdir(parents=True)
    columns = ", ".join(f"{n} {t}" for n, t in store.OP_EVENT_COLUMNS)
    now = datetime.now(UTC)
    old = (now - timedelta(hours=1)).isoformat()
    recent = (now + timedelta(seconds=30)).isoformat()  # stays in the last minute
    insert = (
        "INSERT INTO op_events (ts, element_id, operation, event, level, message, host) "
        "VALUES (?, 'MOD-004', 'op', 'e/e', 'info', 'm', 'default')"
    )
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute(
            f"CREATE TABLE op_events (seq INTEGER PRIMARY KEY AUTOINCREMENT, {columns})"
        )
        conn.execute("CREATE INDEX op_events_element ON op_events (element_id, seq)")
        conn.execute("CREATE INDEX op_events_run ON op_events (run_id, seq)")
        conn.executemany(insert, ((old,) for _ in range(1_000_000 - 7)))
        conn.executemany(insert, [(recent,)] * 7)
        conn.execute(f"PRAGMA user_version = {OP_STORE_VERSION}")

    health = registry_tools.agent_health(rated)

    assert health["storage"]["op_events_per_minute"] == 7
    with closing(sqlite3.connect(path)) as conn:
        plan = [
            row[3]
            for row in conn.execute(
                f"EXPLAIN QUERY PLAN {store.OP_EVENTS_SINCE_SQL}", (old,)
            )
        ]
    assert plan and not any("SCAN" in step for step in plan), plan
    assert any("op_events_ts" in step for step in plan), plan


@verifies("COM-1010")
def test_agent_health_log_tree_walked_once(tmp_path, monkeypatch):
    """Two calls in a row over 20 000 log files walk the log tree once."""
    import os

    from src.agents import registry as agents_registry
    from src.mcp import registry_tools

    monkeypatch.setattr(agents_registry, "validate_role_skills", lambda *a, **k: None)
    logs = tmp_path.resolve() / "logs"
    for name, count in (("a", 10_000), ("b", 6_000), ("c", 3_000), ("d", 1_000)):
        (logs / name).mkdir(parents=True)
        for i in range(count):
            (logs / name / f"{i}.fixture").write_bytes(b"x")
    prefix = f"{logs}{os.sep}"
    measured: list[str] = []
    real_lstat = os.lstat

    def counting_lstat(path, *args, **kwargs):
        name = os.fspath(path)
        if name.startswith(prefix) and name.endswith(".fixture"):
            measured.append(name)
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", counting_lstat)

    first = registry_tools.agent_health(tmp_path)
    second = registry_tools.agent_health(tmp_path)

    assert len(measured) == 20_000
    expected = [
        {"path": "logs/a", "size_bytes": 10_000},
        {"path": "logs/b", "size_bytes": 6_000},
        {"path": "logs/c", "size_bytes": 3_000},
    ]
    assert first["largest_log_roots"] == expected
    assert second["largest_log_roots"] == expected


@verifies("COM-1010")
def test_held_log_root_sizes_measured_again_without_waiting(tmp_path, monkeypatch):
    """Old held sizes are answered at once while one new measurement runs."""
    import threading

    from src.mcp import registry_tools

    log = tmp_path / "logs" / "a" / "f.log"
    log.parent.mkdir(parents=True)
    log.write_bytes(b"x")
    held = registry_tools._held_largest_log_roots
    assert held(tmp_path) == [{"path": "logs/a", "size_bytes": 1}]
    log.write_bytes(b"xx")

    release = threading.Event()
    walks: list[threading.Thread] = []
    real_measure = registry_tools._largest_log_roots

    def blocked_measure(project):
        walks.append(threading.current_thread())
        assert release.wait(10)
        return real_measure(project)

    monkeypatch.setattr(registry_tools, "_largest_log_roots", blocked_measure)
    monkeypatch.setattr(registry_tools, "LOG_ROOTS_REFRESH_S", 0.0)
    try:
        for _ in range(2):
            assert held(tmp_path) == [{"path": "logs/a", "size_bytes": 1}]
    finally:
        monkeypatch.setattr(registry_tools, "LOG_ROOTS_REFRESH_S", 3600.0)
        release.set()
    for thread in threading.enumerate():
        if thread.name == "log-roots-refresh":
            thread.join(10)

    assert len(walks) == 1 and walks[0] is not threading.current_thread()
    assert held(tmp_path) == [{"path": "logs/a", "size_bytes": 2}]


@verifies("REQ-099")
def test_hosts_health_reuses_held_probes_and_skips_model_refresh(tmp_path, monkeypatch):
    """Warm _hosts_health calls never block on HTTP/SSH probes or refresh_if_changed."""
    import threading
    from types import SimpleNamespace

    from src.mcp import registry_tools
    from src.storage import filesystem

    attrs = {
        "base_url": "http://h/ui",
        "mcp_url": "http://h/mcp",
        "address": "user@stand",
        "ui_port": 3000,
        "mcp_port": 8000,
        "current_revision": "r1",
    }
    elems = [SimpleNamespace(id="HOST-1", element_type="host", attributes=attrs)]
    refresh_calls: list[bool] = []

    def tracking_shared_storage(project_path, *, refresh=True):
        refresh_calls.append(refresh)
        return SimpleNamespace(
            list_all=lambda: elems,
            refresh_in_background=lambda: None,
        )

    monkeypatch.setattr(filesystem, "shared_storage", tracking_shared_storage)

    probe_state = {"ok": True}
    release = threading.Event()
    blocking = {"enabled": False}
    probe_threads: list[threading.Thread] = []

    def probe_url(url):
        if blocking["enabled"]:
            probe_threads.append(threading.current_thread())
            assert release.wait(10)
        return {"url": url, "ok": probe_state["ok"], "status": 200, "error": None}

    def probe_addr(addr):
        return {"address": addr, "ok": probe_state["ok"], "error": None}

    def host_vers(addr):
        return {"node": "22.0.0", "python": "3.14.0"}

    monkeypatch.setattr(registry_tools, "_probe_url", probe_url)
    monkeypatch.setattr(registry_tools, "_probe_address", probe_addr)
    monkeypatch.setattr(registry_tools, "_host_versions", host_vers)

    (first,) = registry_tools._hosts_health(tmp_path)
    assert first["live"] is True
    assert refresh_calls == [False]

    # Warm call within TTL: returns held probes immediately without re-probing.
    probe_state["ok"] = False
    blocking["enabled"] = True
    (warm,) = registry_tools._hosts_health(tmp_path)
    assert warm["live"] is True
    assert probe_threads == []
    assert refresh_calls == [False, False]

    # Expired TTL: callers still return held probes immediately while one
    # background thread refreshes them.
    monkeypatch.setattr(registry_tools, "HOST_PROBES_REFRESH_S", 0.0)
    try:
        for _ in range(2):
            (stale,) = registry_tools._hosts_health(tmp_path)
            assert stale["live"] is True
    finally:
        monkeypatch.setattr(registry_tools, "HOST_PROBES_REFRESH_S", 3600.0)
        release.set()
    for thread in threading.enumerate():
        if thread.name == "host-probes-refresh":
            thread.join(10)

    assert probe_threads and all(
        t is not threading.current_thread() for t in probe_threads
    )
    (refreshed,) = registry_tools._hosts_health(tmp_path)
    assert refreshed["live"] is False


@verifies("REQ-099")
def test_host_load_reuses_held_top_process_without_blocking(monkeypatch):
    """Warm _host_load calls under high load do not block on synchronous ps."""
    import threading

    from src.mcp import registry_tools

    monkeypatch.setattr(registry_tools.os, "cpu_count", lambda: 4)
    monkeypatch.setattr(registry_tools.os, "getloadavg", lambda: (8.0, 8.0, 8.0))

    release = threading.Event()
    calls: list[threading.Thread] = []
    phase = {"second": False}

    def fake_top():
        calls.append(threading.current_thread())
        if phase["second"]:
            assert release.wait(10)
            return {"pid": 2, "cpu_percent": 50.0, "command": "later"}
        return {"pid": 1, "cpu_percent": 99.0, "command": "first"}

    monkeypatch.setattr(registry_tools, "_top_process", fake_top)

    first = registry_tools._host_load()
    assert first is not None and first["top_process"]["command"] == "first"
    assert len(calls) == 1

    # Warm call within TTL: does not call _top_process again.
    phase["second"] = True
    warm = registry_tools._host_load()
    assert warm is not None and warm["top_process"]["command"] == "first"
    assert len(calls) == 1

    # Expired TTL: answers immediately with held value and refreshes in background.
    monkeypatch.setattr(registry_tools, "TOP_PROCESS_REFRESH_S", 0.0)
    try:
        for _ in range(2):
            stale = registry_tools._host_load()
            assert stale is not None and stale["top_process"]["command"] == "first"
    finally:
        monkeypatch.setattr(registry_tools, "TOP_PROCESS_REFRESH_S", 3600.0)
        release.set()
    for thread in threading.enumerate():
        if thread.name == "top-process-refresh":
            thread.join(10)

    assert len(calls) == 2 and calls[1] is not threading.current_thread()
    refreshed = registry_tools._host_load()
    assert refreshed is not None and refreshed["top_process"]["command"] == "later"


@verifies("REQ-099")
def test_fold_deterministic_failure_share_is_incremental(tmp_path, monkeypatch):
    """_fold_deterministic_failure_share folds only new evaluation/run and plan/applied events."""
    from src.journal.writer import JournalWriter
    from src.mcp import registry_tools
    from tests.needs_plugin import plugin_or_skip

    plugin_or_skip(
        "delivery.deterministic_failure_share", "deterministic_failure_share_state"
    )
    _make_project(tmp_path)
    writer = JournalWriter(tmp_path)
    writer.append("evaluation/run", {"quality": "pass", "acceptance_results": []})
    writer.append(
        "evaluation/run",
        {
            "quality": "fail",
            "acceptance_results": [{"kind": "deterministic", "status": "fail"}],
        },
    )
    writer.append(
        "plan/applied",
        {"plan_id": "PLAN-1", "revision": 1, "fix_rounds": 2},
    )

    first = registry_tools._fold_deterministic_failure_share(tmp_path)
    assert first is not None
    assert first["verifications"] == 2
    assert first["failed_deterministic"] == 1
    assert first["share"] == 0.5
    assert first["fix_rounds_per_plan"] == {"PLAN-1": 2}

    # Append a pattern-mismatch verification and a plan revision bump without fix_rounds.
    writer.append(
        "evaluation/run",
        {
            "quality": "fail",
            "acceptance_results": [
                {
                    "kind": "deterministic",
                    "status": "fail",
                    "reason_class": "criterion_pattern_mismatch",
                }
            ],
        },
    )
    writer.append(
        "plan/applied",
        {"plan_id": "PLAN-1", "revision": 2},
    )

    second = registry_tools._fold_deterministic_failure_share(tmp_path)
    assert second is not None
    assert second["verifications"] == 3
    assert second["failed_deterministic"] == 1
    assert second["criterion_pattern_mismatch"] == 1
    assert second["fix_rounds_per_plan"] == {"PLAN-1": 2}


@verifies("COM-2877")
def test_agent_health_no_refresh_wait(tmp_path: Path, monkeypatch):
    """While another thread holds a fingerprint walk open, agent_health returns
    before the walk is released; a later call shows a host added on disk once
    the background refresh completes."""
    import threading
    import time
    from concurrent.futures import ThreadPoolExecutor

    from src.mcp import registry_tools
    from src.storage.filesystem import FilesystemStorage, shared_storage

    monkeypatch.setenv("SPEC_EDITOR_FINGERPRINT_REUSE_MS", "0")
    (tmp_path / "methodology.yaml").write_text(
        "name: test\nversion: '1.0'\naspects:\n  - name: hosts\n    title: Hosts\n"
        "    element_types:\n      - name: host\n        title: Host\n",
        encoding="utf-8",
    )
    (tmp_path / "source").mkdir()
    hosts_dir = tmp_path / "aspects" / "hosts"
    hosts_dir.mkdir(parents=True)
    host_template = "---\nid: {id}\naspect: hosts\nelement_type: host\ntitle: {id}\nstatus: draft\n---\nBody\n"
    (hosts_dir / "HOST-001.md").write_text(
        host_template.format(id="HOST-001"), encoding="utf-8"
    )
    monkeypatch.setattr(
        registry_tools,
        "_probe_url",
        lambda url: {"url": url, "ok": True, "status": 200, "error": None},
    )
    monkeypatch.setattr(
        registry_tools,
        "_probe_address",
        lambda addr: {"address": addr, "ok": True, "error": None},
    )
    monkeypatch.setattr(registry_tools, "_host_versions", lambda addr: {})

    storage = shared_storage(tmp_path)
    handler = MCPHandler(project_path=tmp_path, writable=False)

    initial = registry_tools.agent_health(tmp_path)
    assert [h["id"] for h in initial["hosts"]] == ["HOST-001"]
    served_initial = _call(handler, "agent_health", {"project_path": str(tmp_path)})
    assert [h["id"] for h in served_initial["hosts"]] == ["HOST-001"]

    walking, release = threading.Event(), threading.Event()
    real_walk = FilesystemStorage._fingerprint_aspects

    def held_walk(self, *args, **kwargs):
        walking.set()
        assert release.wait(30)
        return real_walk(self, *args, **kwargs)

    (hosts_dir / "HOST-002.md").write_text(
        host_template.format(id="HOST-002"), encoding="utf-8"
    )
    monkeypatch.setattr(FilesystemStorage, "_fingerprint_aspects", held_walk)
    holder = threading.Thread(target=storage.refresh_if_changed, daemon=True)
    holder.start()
    try:
        assert walking.wait(10)
        with ThreadPoolExecutor(max_workers=1) as pool:
            direct = pool.submit(registry_tools.agent_health, tmp_path).result(
                timeout=10
            )
            via_mcp = pool.submit(
                _call, handler, "agent_health", {"project_path": str(tmp_path)}
            ).result(timeout=10)
        assert not release.is_set() and holder.is_alive()
        assert [h["id"] for h in direct["hosts"]] == ["HOST-001"]
        assert [h["id"] for h in via_mcp["hosts"]] == ["HOST-001"]
    finally:
        release.set()
        holder.join(10)

    # Restore unblocked walk and write a new host with no external refresh call:
    # _hosts_health triggers refresh_in_background so a later call sees HOST-003.
    monkeypatch.setattr(FilesystemStorage, "_fingerprint_aspects", real_walk)
    (hosts_dir / "HOST-003.md").write_text(
        host_template.format(id="HOST-003"), encoding="utf-8"
    )
    deadline = time.monotonic() + 10
    seen_ids: set[str] = set()
    while "HOST-003" not in seen_ids and time.monotonic() < deadline:
        seen_ids = {h["id"] for h in registry_tools.agent_health(tmp_path)["hosts"]}
        time.sleep(0.05)
    assert {"HOST-001", "HOST-002", "HOST-003"} <= seen_ids


@verifies("REQ-409", "REQ-409.hold_screen_load_budget")
def test_agent_health_reuses_registry_and_modules_until_config_changes(
    tmp_path: Path, monkeypatch
):
    """Warm agent_health reuses parsed registry and modules while config files stay unchanged."""
    from src import modules as modules_mod
    from src.agents.registry import AgentRegistry
    from src.mcp import registry_tools

    _make_project(tmp_path)
    _install_example_agents_yaml(tmp_path)

    registry_loads = 0
    real_load = AgentRegistry._load.__func__

    @classmethod
    def counting_load(cls, project_path, path, *, routing):
        nonlocal registry_loads
        registry_loads += 1
        return real_load(cls, project_path, path, routing=routing)

    monkeypatch.setattr(AgentRegistry, "_load", counting_load)

    local_loads = 0
    real_local = modules_mod._load_local

    def counting_local(project_path):
        nonlocal local_loads
        local_loads += 1
        return real_local(project_path)

    monkeypatch.setattr(modules_mod, "_load_local", counting_local)

    first = registry_tools.agent_health(tmp_path)
    assert registry_loads == 1
    loads_after_first = local_loads

    second = registry_tools.agent_health(tmp_path)
    assert registry_loads == 1
    assert local_loads == loads_after_first
    assert set(second["agents"]) == set(first["agents"])

    # Updating local.yaml invalidates both registry and module caches immediately.
    (tmp_path / "local.yaml").write_text(
        "modules:\n  memory: sqlite\n", encoding="utf-8"
    )
    third = registry_tools.agent_health(tmp_path)
    assert registry_loads == 2
    assert local_loads > loads_after_first
    assert third["memory_backend"] == "sqlite"


@verifies("REQ-409", "REQ-409.hold_screen_load_budget")
def test_agent_health_warm_revalidates_agent_stats_and_role_queue_in_background(
    tmp_path: Path, monkeypatch
):
    """Expired warm agent_stats and role_queue snapshots answer immediately and refresh off-thread."""
    import threading

    from src.journal.writer import JournalWriter
    from src.mcp import registry_tools

    _make_project(tmp_path)
    _install_example_agents_yaml(tmp_path)
    writer = JournalWriter(tmp_path)
    writer.append(
        "delivery/workers-slots-started",
        {"role": "coding", "configured_slots": 2},
    )

    stats_release = threading.Event()
    stats_threads: list[threading.Thread] = []
    stats_phase = {"second": False}

    def fake_read_stats(project_path):
        stats_threads.append(threading.current_thread())
        if stats_phase["second"]:
            assert stats_release.wait(10)
            return {"agents": {"coder-1": {"calls": 9}}}
        return {"agents": {"coder-1": {"calls": 1}}}

    monkeypatch.setattr(registry_tools, "_read_agent_stats_direct", fake_read_stats)

    queue_release = threading.Event()
    queue_threads: list[threading.Thread] = []
    queue_phase = {"second": False}

    def fake_measure_queue(project_path, key, roles):
        queue_threads.append(threading.current_thread())
        if queue_phase["second"]:
            assert queue_release.wait(10)
            entries = {"coding": [{"status": "claimed"}, {"status": "queued"}]}
        else:
            entries = {"coding": []}
        with registry_tools._role_queue_lock:
            registry_tools._held_role_queue_cache[key] = (
                registry_tools.time.monotonic(),
                entries,
            )
        return entries

    monkeypatch.setattr(registry_tools, "_measure_role_queue", fake_measure_queue)

    first = registry_tools.agent_health(tmp_path)
    assert first["agents"]["coder-1"]["calls"] == 1
    assert first["role_slots"]["roles"]["coding"]["busy"] == 0
    assert len(stats_threads) == 1 and len(queue_threads) == 1

    # Warm calls within TTL do not re-enter either slow path.
    stats_phase["second"] = True
    queue_phase["second"] = True
    warm = registry_tools.agent_health(tmp_path)
    assert warm["agents"]["coder-1"]["calls"] == 1
    assert warm["role_slots"]["roles"]["coding"]["busy"] == 0
    assert len(stats_threads) == 1 and len(queue_threads) == 1

    # Expired TTL: callers still return held values without waiting while background threads refresh.
    monkeypatch.setattr(registry_tools, "AGENT_STATS_REFRESH_S", 0.0)
    monkeypatch.setattr(registry_tools, "ROLE_QUEUE_REFRESH_S", 0.0)
    try:
        for _ in range(2):
            stale = registry_tools.agent_health(tmp_path)
            assert stale["agents"]["coder-1"]["calls"] == 1
            assert stale["role_slots"]["roles"]["coding"]["busy"] == 0
    finally:
        monkeypatch.setattr(registry_tools, "AGENT_STATS_REFRESH_S", 3600.0)
        monkeypatch.setattr(registry_tools, "ROLE_QUEUE_REFRESH_S", 3600.0)
        stats_release.set()
        queue_release.set()

    for thread in threading.enumerate():
        if thread.name in ("agent-stats-refresh", "role-queue-refresh"):
            thread.join(10)

    assert (
        len(stats_threads) == 2 and stats_threads[1] is not threading.current_thread()
    )
    assert (
        len(queue_threads) == 2 and queue_threads[1] is not threading.current_thread()
    )
    refreshed = registry_tools.agent_health(tmp_path)
    assert refreshed["agents"]["coder-1"]["calls"] == 9
    assert refreshed["role_slots"]["roles"]["coding"]["busy"] == 1
    assert refreshed["role_slots"]["roles"]["coding"]["queue_depth"] == 1


@verifies("REQ-409", "REQ-409.hold_screen_load_budget")
def test_agent_health_incremental_folds_update_accurately_over_large_window(
    tmp_path: Path, monkeypatch
):
    """Incremental folds for heartbeats, permits, deploys, criteria and profile decisions stay accurate."""
    from datetime import UTC, datetime, timedelta

    from src.journal.writer import JournalWriter
    from src.mcp import registry_tools

    (tmp_path / "methodology.yaml").write_text(
        "name: test\nversion: '1.0'\naspects:\n  - name: hosts\n    title: Hosts\n"
        "    element_types:\n      - name: host\n        title: Host\n",
        encoding="utf-8",
    )
    (tmp_path / "source").mkdir()
    hosts_dir = tmp_path / "aspects" / "hosts"
    hosts_dir.mkdir(parents=True)
    (hosts_dir / "HOST-1.md").write_text(
        "---\nid: HOST-1\naspect: hosts\nelement_type: host\ntitle: HOST-1\nstatus: draft\n---\n",
        encoding="utf-8",
    )
    _install_example_agents_yaml(tmp_path)
    monkeypatch.setattr(
        registry_tools,
        "_probe_url",
        lambda url: {"url": url, "ok": True, "status": 200, "error": None},
    )
    monkeypatch.setattr(
        registry_tools,
        "_probe_address",
        lambda addr: {"address": addr, "ok": True, "error": None},
    )
    monkeypatch.setattr(registry_tools, "_host_versions", lambda addr: {})

    writer = JournalWriter(tmp_path)
    now = datetime.now(UTC)
    old_ts = (now - timedelta(hours=2)).isoformat()
    recent_ts = now.isoformat()

    for i in range(40):
        writer.append(
            "agent/heartbeat",
            {"pid": 5000 + (i % 2), "dropped_log_records_last_hour": i},
            ts=old_ts if i < 35 else recent_ts,
        )
        writer.append(
            "worker/permit-timeout",
            {"held": False, "role": "coding"},
            ts=old_ts if i < 38 else recent_ts,
        )
    writer.append("deploy/failed", {"host": "HOST-1"})
    writer.append("verify/criterion-started", {"host": "HOST-1", "ref": "REQ-409#AC-1"})
    writer.append(
        "llm/profile-decision",
        {
            "profile": "reasoning",
            "route_index": 0,
            "provider": "openai",
            "model": "gpt-5",
            "decision": "suspended",
        },
    )

    first = registry_tools.agent_health(tmp_path)
    assert first["dropped_log_records_last_hour"]["5000"] == 38
    assert first["dropped_log_records_last_hour"]["5001"] == 39
    assert first["worker_permits"]["timeouts_per_minute"] == 2
    host1 = {h["id"]: h for h in first["hosts"]}["HOST-1"]
    assert host1["consecutive_failed_deploys"] == 1
    assert host1["running_criteria"] == ["REQ-409#AC-1"]
    assert first["agents"]["coder-1"]["health"] == "error"

    # Append tail events of each kind and verify incremental folds update cleanly.
    writer.append(
        "agent/heartbeat",
        {"pid": 5000, "dropped_log_records_last_hour": 77},
        ts=recent_ts,
    )
    writer.append(
        "worker/permit-timeout",
        {"held": False, "role": "coding"},
        ts=recent_ts,
    )
    writer.append("host/deployed", {"host": "HOST-1", "commit": "abc123"})
    writer.append(
        "verify/criterion-finished", {"host": "HOST-1", "ref": "REQ-409#AC-1"}
    )
    writer.append(
        "llm/profile-decision",
        {
            "profile": "reasoning",
            "route_index": 0,
            "provider": "openai",
            "model": "gpt-5",
            "decision": "resumed",
        },
    )

    second = registry_tools.agent_health(tmp_path)
    assert second["dropped_log_records_last_hour"]["5000"] == 77
    assert second["worker_permits"]["timeouts_per_minute"] == 3
    host1 = {h["id"]: h for h in second["hosts"]}["HOST-1"]
    assert host1["consecutive_failed_deploys"] == 0
    assert host1["last_deploy"]["commit"] == "abc123"
    assert host1["running_criteria"] == []
    assert second["agents"]["coder-1"]["suspended_routes"] == []


@verifies("REQ-409", "REQ-409.hold_screen_load_budget")
def test_agent_health_reuses_host_summaries_and_revalidates_op_rate(
    tmp_path: Path, monkeypatch
):
    """Warm agent_health reuses cached host summaries until summary_generation changes
    and revalidates expired op_events_per_minute off-thread."""
    import threading

    from src.mcp import registry_tools
    from src.storage.filesystem import shared_storage
    from src.storage.models import Element, ElementStatus

    (tmp_path / "methodology.yaml").write_text(
        "name: test\nversion: '1.0'\naspects:\n  - name: hosts\n    title: Hosts\n"
        "    element_types:\n      - name: host\n        title: Host\n",
        encoding="utf-8",
    )
    (tmp_path / "source").mkdir()
    storage = shared_storage(tmp_path)
    storage.write_element(
        Element(
            id="HOST-1",
            aspect="hosts",
            element_type="host",
            title="HOST-1",
            status=ElementStatus.DRAFT,
        )
    )
    _install_example_agents_yaml(tmp_path)
    monkeypatch.setattr(
        registry_tools,
        "_probe_url",
        lambda url: {"url": url, "ok": True, "status": 200, "error": None},
    )
    monkeypatch.setattr(
        registry_tools,
        "_probe_address",
        lambda addr: {"address": addr, "ok": True, "error": None},
    )
    monkeypatch.setattr(registry_tools, "_host_versions", lambda addr: {})

    rate_release = threading.Event()
    rate_threads: list[threading.Thread] = []
    rate_phase = {"second": False}

    def fake_read_rate(project_path, now):
        rate_threads.append(threading.current_thread())
        if rate_phase["second"]:
            assert rate_release.wait(10)
            return 42
        return 5

    monkeypatch.setattr(
        registry_tools, "_read_op_events_per_minute_direct", fake_read_rate
    )

    first = registry_tools.agent_health(tmp_path)
    assert [h["id"] for h in first["hosts"]] == ["HOST-1"]
    assert first["storage"]["op_events_per_minute"] == 5
    assert len(rate_threads) == 1

    gen_before = storage.summary_generation()
    rate_phase["second"] = True
    monkeypatch.setattr(registry_tools, "OP_EVENTS_RATE_REFRESH_S", 0.0)
    try:
        warm = registry_tools.agent_health(tmp_path)
        assert [h["id"] for h in warm["hosts"]] == ["HOST-1"]
        assert warm["storage"]["op_events_per_minute"] == 5
        assert storage.summary_generation() == gen_before
    finally:
        monkeypatch.setattr(registry_tools, "OP_EVENTS_RATE_REFRESH_S", 3600.0)
        rate_release.set()

    for thread in threading.enumerate():
        if thread.name == "op-events-rate-refresh":
            thread.join(10)

    assert len(rate_threads) == 2 and rate_threads[1] is not threading.current_thread()
    storage.write_element(
        Element(
            id="HOST-2",
            aspect="hosts",
            element_type="host",
            title="HOST-2",
            status=ElementStatus.DRAFT,
        )
    )
    refreshed = registry_tools.agent_health(tmp_path)
    assert sorted(h["id"] for h in refreshed["hosts"]) == ["HOST-1", "HOST-2"]
    assert refreshed["storage"]["op_events_per_minute"] == 42


@verifies("REQ-409", "REQ-409.hold_screen_load_budget")
def test_agent_health_batches_tail_reads_and_skips_supervisor_log(
    tmp_path: Path, monkeypatch
):
    """Warm agent_health batches all kind tail reads into one last_seq + one iter_events query
    and never scans runtime/supervisor.log."""
    from src.journal.reader import JournalReader
    from src.journal.writer import JournalWriter
    from src.mcp import registry_tools

    _make_project(tmp_path)
    _install_example_agents_yaml(tmp_path)
    writer = JournalWriter(tmp_path)
    writer.append("agent/heartbeat", {"pid": 9000, "dropped_log_records_last_hour": 2})
    writer.append("evaluation/run", {"quality": "pass", "acceptance_results": []})
    writer.append("ops/git-objects", {"objects_bytes": 100, "garbage": 0})

    # Place a refusal incident and a supervisor.log that must not be read by agent_health.
    inc_dir = tmp_path / "runtime" / "incidents"
    inc_dir.mkdir(parents=True, exist_ok=True)
    (inc_dir / "journal-write-refused.jsonl").write_text(
        '{"kind": "incident/journal-write-refused", "ts": "2026-12-07T00:00:00Z"}\n',
        encoding="utf-8",
    )
    sup_log = tmp_path / "runtime" / "supervisor.log"
    sup_log.write_text("incident/journal-write-refused line\n", encoding="utf-8")

    # Warm up caches.
    monkeypatch.setattr(registry_tools, "AGENT_STATS_REFRESH_S", 3600.0)
    first = registry_tools.agent_health(tmp_path)
    assert first["git_objects"]["objects_bytes"] == 100

    # Append an unrelated event so the journal head moves by 1.
    writer.append("engine/rule-ran", {"rule": "tick"})

    target_project = tmp_path.resolve()
    last_seq_calls = 0
    iter_calls = 0
    real_last_seq = JournalReader.last_seq
    real_iter = JournalReader.iter_events

    def counting_last_seq(self):
        nonlocal last_seq_calls
        if Path(self._project_path).resolve() == target_project:
            last_seq_calls += 1
        return real_last_seq(self)

    def counting_iter(self, *args, **kwargs):
        nonlocal iter_calls
        if Path(self._project_path).resolve() == target_project:
            iter_calls += 1
        return real_iter(self, *args, **kwargs)

    real_read_text = Path.read_text

    def forbid_supervisor_log(self, *args, **kwargs):
        if self.name == "supervisor.log":
            pytest.fail("agent_health must not read runtime/supervisor.log")
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(JournalReader, "last_seq", counting_last_seq)
    monkeypatch.setattr(JournalReader, "iter_events", counting_iter)
    monkeypatch.setattr(Path, "read_text", forbid_supervisor_log)

    warm = registry_tools.agent_health(tmp_path)
    assert warm["git_objects"]["objects_bytes"] == 100
    assert last_seq_calls == 1
    assert iter_calls == 1
