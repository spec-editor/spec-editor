"""Tests for the journal-backed MCP tools: journal_query, projection_get,
list_hosts (src/mcp/journal_tools.py, wired into src/mcp/server.py).
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml

from src.journal.writer import JournalWriter
from src.mcp.server import MCPHandler
from src.storage.filesystem import FilesystemStorage
from src.storage.models import Element, ElementStatus
from src.tracing import verifies
from tests._methodology_fixture import SAMPLE_METHODOLOGY_PATH

# ======================================================================
# Helpers
# ======================================================================


def _make_storage(tmp_path: Path) -> FilesystemStorage:
    """Minimal FilesystemStorage using the real waterfall implementation/sources
    element types (host, source) so list_hosts has
    something realistic to group.
    """
    (tmp_path / "methodology.yaml").write_text(
        """name: test
version: '1.0'
aspects:
  - name: implementation
    title: Implementation
    element_types:
      - name: host
        title: Host
        attributes:
          - name: kind
            type: string
            title: Kind
          - name: log_channel
            type: string
            title: Log channel
          - name: base_url
            type: string
            title: Base URL
          - name: commit
            type: string
            title: Commit
          - name: deployed_at
            type: string
            title: Deployed at
          - name: plan_id
            type: string
            title: Plan
      - name: code_artifact
        title: Code Artifact
  - name: sources
    title: Sources
    element_types:
      - name: source
        title: Source
        attributes:
          - name: host
            type: string
            title: Host id
""",
        encoding="utf-8",
    )
    # Start with a complete kernel so the handler does not journal schema
    # additions amid the events whose query/fold behavior this file checks.
    from src.config.methodology import load_methodology

    with patch("src.config.methodology._journal_kernel_items"):
        method = load_methodology(tmp_path / "methodology.yaml")
    (tmp_path / "methodology.yaml").write_text(
        yaml.safe_dump(method.model_dump(mode="json"))
    )
    (tmp_path / "source").mkdir(exist_ok=True)
    return FilesystemStorage(tmp_path)


def _call(handler: MCPHandler, name: str, arguments: dict) -> dict:
    result = handler.handle_request(
        "tools/call", {"name": name, "arguments": arguments}
    )
    assert "isError" not in result, result
    return json.loads(result["content"][0]["text"])


def _call_error(handler: MCPHandler, name: str, arguments: dict) -> dict:
    """A refused call: its error answer is flagged ``isError`` (COM-1047)."""
    result = handler.handle_request(
        "tools/call", {"name": name, "arguments": arguments}
    )
    assert result.get("isError") is True, result
    return json.loads(result["content"][0]["text"])


@pytest.fixture(
    params=[
        None,
        "no successful repository read",
        "repository read denied: Read src/checkout.py",
    ],
    ids=["read", "unread", "denied"],
)
def plan_unread_mark(request):
    if request.param is None:
        return None
    return {"run_id": "run-plan", "reason": request.param}


@pytest.fixture
def delivery_card_extension(monkeypatch):
    """Supply the delivery extension's facts for core card rendering (COM-637)."""
    from src.extensions import registry
    from src.extensions.points import DeliveryPoint, NullExtension
    from src.hooks import get_plugins
    from src.mcp import journal_tools

    get_plugins()
    extension = NullExtension(DeliveryPoint)
    task_ids = {"PLAN-1::T1", "PLAN-1::T2", "PLAN-1::FIX-1"}
    monkeypatch.setattr(extension, "delivery_role", lambda event: "coding")
    monkeypatch.setattr(
        extension, "is_plan_task_id", lambda task_id, plan: task_id in task_ids
    )
    monkeypatch.setitem(registry._registered, "delivery", extension)
    original = journal_tools.projection_get

    def projected(project_path, *, key):
        if key == "delivery_state":
            return {
                "state": {
                    "elements": {
                        element: {"plan_id": "PLAN-1"}
                        for element in ("SRC-196", "HOST-001")
                    },
                    "plans": {"PLAN-1": {"status": "in_progress"}},
                }
            }
        return original(project_path, key=key)

    monkeypatch.setattr(journal_tools, "projection_get", projected)


# ======================================================================
# Tool registration: RO + RW mode
# ======================================================================


class TestToolRegistration:
    def test_tools_listed_in_rw_mode(self, tmp_path: Path) -> None:
        _make_storage(tmp_path)
        handler = MCPHandler(project_path=tmp_path, writable=True)
        result = handler.handle_request("tools/list")
        names = {t["name"] for t in result["tools"]}
        assert {
            "journal_query",
            "projection_get",
            "list_hosts",
            "tree",
            "element_view",
        } <= names

    def test_tools_listed_in_ro_mode(self, tmp_path: Path) -> None:
        _make_storage(tmp_path)
        handler = MCPHandler(project_path=tmp_path, writable=False)
        result = handler.handle_request("tools/list")
        names = {t["name"] for t in result["tools"]}
        assert {
            "journal_query",
            "projection_get",
            "list_hosts",
            "tree",
            "element_view",
        } <= names
        # And still no write tools leak through in RO mode.
        assert "write_element" not in names


# ======================================================================
# journal_query
# ======================================================================


class TestJournalQuery:
    def test_no_journal_dir_returns_empty_not_error(self, tmp_path: Path) -> None:
        _make_storage(tmp_path)
        handler = MCPHandler(project_path=tmp_path, writable=False)
        data = _call(handler, "journal_query", {"project_path": str(tmp_path)})
        assert data == {"events": [], "count": 0, "last_seq": 0, "truncated": False}

    def test_invalid_kind_pattern_is_error(self, tmp_path: Path) -> None:
        _make_storage(tmp_path)
        handler = MCPHandler(project_path=tmp_path, writable=False)
        data = _call_error(
            handler,
            "journal_query",
            {"project_path": str(tmp_path), "kinds": ["Not Valid"]},
        )
        assert "error" in data

    def _write_sample_events(self, tmp_path: Path) -> None:
        writer = JournalWriter(tmp_path)
        writer.append("run/start", {}, run_id="R1", agent="coding")
        writer.append(
            "tool/call", {"tool": "read_element"}, run_id="R1", agent="coding"
        )
        writer.append(
            "tool/call", {"tool": "write_element"}, run_id="R1", agent="tester"
        )
        writer.append("task/done", {}, run_id="R1", agent="coding")
        writer.append("run/end", {}, run_id="R1", agent="coding")

    def test_filters_by_kind_and_agent(self, tmp_path: Path) -> None:
        _make_storage(tmp_path)
        self._write_sample_events(tmp_path)
        handler = MCPHandler(project_path=tmp_path, writable=False)

        data = _call(
            handler,
            "journal_query",
            {"project_path": str(tmp_path), "kinds": ["tool/call"]},
        )
        assert data["count"] == 2
        assert all(e["kind"] == "tool/call" for e in data["events"])

        data = _call(
            handler,
            "journal_query",
            {"project_path": str(tmp_path), "kinds": ["tool/call"], "agent": "tester"},
        )
        assert data["count"] == 1
        assert data["events"][0]["agent"] == "tester"

    def test_min_seq_filter(self, tmp_path: Path) -> None:
        _make_storage(tmp_path)
        self._write_sample_events(tmp_path)
        handler = MCPHandler(project_path=tmp_path, writable=False)

        data = _call(
            handler, "journal_query", {"project_path": str(tmp_path), "min_seq": 4}
        )
        assert data["count"] == 2
        assert [e["seq"] for e in data["events"]] == [5, 4]  # default order=desc

    def test_limit_and_truncated(self, tmp_path: Path) -> None:
        _make_storage(tmp_path)
        self._write_sample_events(tmp_path)
        handler = MCPHandler(project_path=tmp_path, writable=False)

        data = _call(
            handler, "journal_query", {"project_path": str(tmp_path), "limit": 2}
        )
        assert data["count"] == 2
        assert data["truncated"] is True
        assert data["last_seq"] == 5
        # desc + limit=2 -> the two most recent events, newest first
        assert [e["seq"] for e in data["events"]] == [5, 4]

    def test_order_asc_vs_desc(self, tmp_path: Path) -> None:
        _make_storage(tmp_path)
        self._write_sample_events(tmp_path)
        handler = MCPHandler(project_path=tmp_path, writable=False)

        asc = _call(
            handler,
            "journal_query",
            {"project_path": str(tmp_path), "limit": 3, "order": "asc"},
        )
        assert [e["seq"] for e in asc["events"]] == [1, 2, 3]
        assert asc["truncated"] is True

        desc = _call(
            handler,
            "journal_query",
            {
                "project_path": str(tmp_path),
                "limit": 3,
                "order": "desc",
                "kinds": ["run/start", "tool/call", "task/done", "run/end"],
            },
        )
        assert [e["seq"] for e in desc["events"]] == [5, 4, 3]
        assert desc["truncated"] is True

    def test_limit_max_2000_clamped(self, tmp_path: Path) -> None:
        _make_storage(tmp_path)
        self._write_sample_events(tmp_path)
        handler = MCPHandler(project_path=tmp_path, writable=False)
        data = _call(
            handler,
            "journal_query",
            {"project_path": str(tmp_path), "limit": 999999},
        )
        assert data["count"] == 5
        assert data["truncated"] is False

    def test_journal_query_element_filter_uses_index(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """SRC-BUG-155/COM-463 AC-1: filtering by element (or elements) must be
        served from the element->seq index (events_by_seqs), never a full
        journal scan (JournalReader.iter_events).
        """
        _make_storage(tmp_path)
        writer = JournalWriter(tmp_path)
        writer.append("element/changed", {}, run_id="R1", elements=["SRC-BUG-100"])
        writer.append("element/changed", {}, run_id="R1", elements=["SRC-BUG-104"])
        writer.append("element/changed", {}, run_id="R1", elements=["OTHER-001"])
        handler = MCPHandler(project_path=tmp_path, writable=False)

        from src.journal.reader import JournalReader

        calls: list[str] = []
        target_root = tmp_path.resolve()
        original_events_by_seqs = JournalReader.events_by_seqs

        def _spy_events_by_seqs(self, seqs):
            if Path(self._project_path).resolve() == target_root:
                calls.append("events_by_seqs")
            return original_events_by_seqs(self, seqs)

        monkeypatch.setattr(JournalReader, "events_by_seqs", _spy_events_by_seqs)

        # Once the element->seq index has been built (index_new above), the
        # per-query lookup must go through events_by_seqs, never re-scan the
        # whole journal via iter_events for the element filter itself.
        original_iter_events = JournalReader.iter_events

        def _spy_iter_events(self, *args, **kwargs):
            if Path(self._project_path).resolve() == target_root:
                calls.append("iter_events")
            return original_iter_events(self, *args, **kwargs)

        monkeypatch.setattr(JournalReader, "iter_events", _spy_iter_events)

        data = _call(
            handler,
            "journal_query",
            {"project_path": str(tmp_path), "element": "SRC-BUG-100"},
        )
        assert data["count"] == 1
        assert data["events"][0]["elements"] == ["SRC-BUG-100"]
        assert "events_by_seqs" in calls

        # The index is now fully built (nothing new to index): a second
        # element-filtered query must resolve purely from the index, with no
        # further pass over the whole journal.
        import src.journal.store as journal_store

        seq_calls: list[set[str]] = []
        original_seqs_for_elements = journal_store.seqs_for_elements

        def _spy_seqs_for_elements(proj, elements):
            if Path(proj).resolve() == target_root:
                seq_calls.append(set(elements))
            return original_seqs_for_elements(proj, elements)

        monkeypatch.setattr(journal_store, "seqs_for_elements", _spy_seqs_for_elements)
        fetched_seq_counts: list[int] = []

        def _spy_events_by_seqs_count(self, seqs):
            seq_list = list(seqs)
            if Path(self._project_path).resolve() == target_root:
                calls.append("events_by_seqs")
                fetched_seq_counts.append(len(seq_list))
            return original_events_by_seqs(self, seq_list)

        monkeypatch.setattr(JournalReader, "events_by_seqs", _spy_events_by_seqs_count)

        calls.clear()
        data = _call(
            handler,
            "journal_query",
            {
                "project_path": str(tmp_path),
                "elements": ["SRC-BUG-100", "SRC-BUG-104"],
            },
        )
        assert {e["elements"][0] for e in data["events"]} == {
            "SRC-BUG-100",
            "SRC-BUG-104",
        }
        assert seq_calls == [{"SRC-BUG-100", "SRC-BUG-104"}]
        assert "events_by_seqs" in calls
        assert "iter_events" not in calls

        # Appending unrelated noise events must not cause full-journal scans
        # or fetch unrelated sequences when filtering with a small limit.
        for idx in range(25):
            writer.append(
                "element/changed", {"idx": idx}, run_id="R2", elements=[f"OTHER-{idx}"]
            )
        calls.clear()
        seq_calls.clear()
        fetched_seq_counts.clear()
        data = _call(
            handler,
            "journal_query",
            {
                "project_path": str(tmp_path),
                "element": "SRC-BUG-100",
                "limit": 1,
                "order": "desc",
            },
        )
        assert data["count"] == 1
        assert data["events"][0]["elements"] == ["SRC-BUG-100"]
        assert seq_calls == [{"SRC-BUG-100"}]
        assert "events_by_seqs" in calls
        assert "iter_events" not in calls
        assert sum(fetched_seq_counts) == 1


# ======================================================================
# projection_get
# ======================================================================


class TestProjectionGet:
    """``projection_get``'s ``agent_stats``-key behaviour is covered by
    the plugin's own test suite (agent_stats is plugin-owned) —
    element_versions is core's only remaining PROJECTIONS key,
    exercised via TestElementVersionsProjection
    (tests/test_element_versions_projection.py) rather than duplicated
    here.
    """

    def test_a_projection_get_error_surfaces_as_a_typed_error_result(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """A failure loading a projection's state (``ProjectionGetError``)
        must reach the caller as a structured ``{"error", "key"}`` result —
        never as an empty/absent state a UI reader could mistake for "no
        data yet" (the Delivery Board's own board-with-empty-lanes bug this
        typed failure exists to prevent).
        """
        from src.journal import projections as projections_mod
        from src.mcp import journal_tools

        def _raise(project_path, key="element_versions"):
            raise projections_mod.ProjectionGetError(key, RuntimeError("boom"))

        # The history reader has its own selected implementation (REQ-174).
        monkeypatch.setattr(
            "src.journal.projections.element_versions.read_element_versions", _raise
        )

        result = journal_tools.projection_get(tmp_path, key="element_versions")

        assert result["key"] == "element_versions"
        assert "state" not in result
        assert "boom" in result["error"]


# ======================================================================
# list_hosts
# ======================================================================


class TestListHosts:
    def _host(self, storage, id_, title, kind, **attrs) -> None:
        storage.write_element(
            Element(
                id=id_,
                aspect="implementation",
                element_type="host",
                title=title,
                status=ElementStatus.CONFIRMED,
                attributes={"kind": kind, **attrs},
            )
        )

    def _bug(self, storage, id_, status, host) -> None:
        storage.write_element(
            Element(
                id=id_,
                aspect="sources",
                element_type="source",
                title=id_,
                status=status,
                attributes={"host": host},
            )
        )

    def test_grouping_and_bugs_open(self, tmp_path: Path) -> None:
        storage = _make_storage(tmp_path)
        (tmp_path / "project.yaml").write_text("key: test\n", encoding="utf-8")
        self._host(
            storage,
            "HOST-001",
            "Production",
            "prod",
            log_channel="loki-prod",
            base_url="https://prod.example.com",
            commit="abc123",
            deployed_at="2026-09-01T00:00:00Z",
            plan_id="PLAN-1",
        )
        self._host(storage, "HOST-002", "Staging", "test")
        self._bug(storage, "SRC-BUG-001", ElementStatus.REVIEWED, "HOST-001")
        self._bug(storage, "SRC-BUG-002", ElementStatus.DRAFT, "HOST-001")
        self._bug(storage, "SRC-BUG-003", ElementStatus.DEPRECATED, "HOST-001")
        self._bug(storage, "SRC-BUG-004", ElementStatus.REVIEWED, "HOST-002")

        handler = MCPHandler(project_path=tmp_path, writable=False)
        data = _call(handler, "list_hosts", {"project_path": str(tmp_path)})

        hosts = data["hosts"]
        assert hosts["dev"] == []
        assert [h["id"] for h in hosts["test"]] == ["HOST-002"]
        (prod,) = hosts["prod"]
        assert prod["id"] == "HOST-001"
        assert prod["status"] == "confirmed"
        assert prod["bugs_open"] == 2
        assert hosts["test"][0]["bugs_open"] == 1
        assert prod["log_channel"] == "loki-prod"
        assert prod["base_url"] == "https://prod.example.com"
        assert prod["commit"] == "abc123"
        assert prod["deployed_at"] == "2026-09-01T00:00:00Z"
        assert prod["plan_id"] == "PLAN-1"

    def test_no_hosts_returns_empty_groups(self, tmp_path: Path) -> None:
        _make_storage(tmp_path)
        handler = MCPHandler(project_path=tmp_path, writable=False)
        data = _call(handler, "list_hosts", {"project_path": str(tmp_path)})
        assert data == {"hosts": {"dev": [], "test": [], "prod": []}}


# ======================================================================
# tree
# ======================================================================


class TestTree:
    def _build_scenario(self, storage: FilesystemStorage) -> None:
        for id_, title, kind, status in (
            ("HOST-001", "Production", "prod", ElementStatus.CONFIRMED),
            ("HOST-002", "Dev box", "dev", ElementStatus.DRAFT),
        ):
            storage.write_element(
                Element(
                    id=id_,
                    aspect="implementation",
                    element_type="host",
                    title=title,
                    status=status,
                    attributes={"kind": kind},
                )
            )

    def test_hosts_grouped_by_kind(self, tmp_path: Path) -> None:
        storage = _make_storage(tmp_path)
        self._build_scenario(storage)
        handler = MCPHandler(project_path=tmp_path, writable=False)

        data = _call(handler, "tree", {"project_path": str(tmp_path)})
        impl = {a["aspect"]: a for a in data["aspects"]}["implementation"]
        (hosts,) = [n for n in impl["nodes"] if n["id"] == "hosts"]
        assert [g["title"] for g in hosts["children"]] == ["dev", "prod"]
        by_kind = {g["title"]: g for g in hosts["children"]}
        assert [c["id"] for c in by_kind["prod"]["children"]] == ["HOST-001"]
        assert [c["id"] for c in by_kind["dev"]["children"]] == ["HOST-002"]

    def test_status_filter_prunes_non_matching_subtree(self, tmp_path: Path) -> None:
        storage = _make_storage(tmp_path)
        self._build_scenario(storage)
        handler = MCPHandler(project_path=tmp_path, writable=False)

        data = _call(
            handler,
            "tree",
            {"project_path": str(tmp_path), "status": "draft"},
        )
        impl = {a["aspect"]: a for a in data["aspects"]}["implementation"]
        (hosts,) = impl["nodes"]
        assert [g["title"] for g in hosts["children"]] == ["dev"]

    def test_unknown_status_is_error(self, tmp_path: Path) -> None:
        storage = _make_storage(tmp_path)
        self._build_scenario(storage)
        handler = MCPHandler(project_path=tmp_path, writable=False)

        data = _call_error(
            handler, "tree", {"project_path": str(tmp_path), "status": "bogus"}
        )
        assert "error" in data

    def test_aspect_filter(self, tmp_path: Path) -> None:
        storage = _make_storage(tmp_path)
        self._build_scenario(storage)
        handler = MCPHandler(project_path=tmp_path, writable=False)

        data = _call(
            handler,
            "tree",
            {"project_path": str(tmp_path), "aspect": "implementation"},
        )
        assert [a["aspect"] for a in data["aspects"]] == ["implementation"]


# ======================================================================
# element_view
# ======================================================================


class TestElementView:
    def test_analysis_task_does_not_invent_delivery_plan(self, tmp_path: Path) -> None:
        storage = _make_storage(tmp_path)
        (tmp_path / "project.yaml").write_text("key: test\n", encoding="utf-8")
        from src.tracing import bind_from_args_or_env

        bind_from_args_or_env(tmp_path)
        storage.write_element(
            Element(
                id="SRC-196",
                aspect="sources",
                element_type="source",
                title="Unapproved source",
                status=ElementStatus.DRAFT,
            )
        )
        JournalWriter(tmp_path).append(
            "task/done",
            {
                "task_id": "analyze-source:SRC-196",
                "role": "analyst-manager",
                "skipped": True,
            },
            elements=["SRC-196"],
        )
        handler = MCPHandler(project_path=tmp_path, writable=False)
        own = _call(
            handler,
            "element_view",
            {"project_path": str(tmp_path), "element_id": "SRC-196"},
        )["own"]
        assert own["plan"] is None
        assert own["tasks"] == []

    @verifies("COM-2850")
    def test_delivery_plan_shows_only_plan_task_runs(
        self, tmp_path: Path, monkeypatch, delivery_card_extension, plan_unread_mark
    ) -> None:
        storage = _make_storage(tmp_path)
        (tmp_path / "project.yaml").write_text("key: test\n", encoding="utf-8")
        from src import tracing

        tracing._process_project = tmp_path.resolve()
        storage.write_element(
            Element(
                id="SRC-196",
                aspect="sources",
                element_type="source",
                title="Source",
                status=ElementStatus.DRAFT,
            )
        )
        writer = JournalWriter(tmp_path)
        writer.append(
            "task/done",
            {
                "task_id": "analyze-source:SRC-196",
                "role": "analyst-manager",
            },
            elements=["SRC-196"],
        )
        writer.append(
            "plan/applied",
            {
                "plan_id": "PLAN-1",
                "tasks": [{"id": "T1", "goal": "Implement"}],
            },
            elements=["SRC-196"],
        )
        writer.append(
            "task/done",
            {
                "task_id": "PLAN-1::T1",
                "role": "coding",
            },
            elements=["SRC-196"],
        )
        from src.mcp import journal_tools

        projection = {
            "state": {
                "elements": {"SRC-196": {"plan_id": "PLAN-1"}},
                "plans": {
                    "PLAN-1": {"status": "in_progress", "unread": plan_unread_mark}
                },
            }
        }
        monkeypatch.setattr(
            journal_tools, "projection_get", lambda *args, **kwargs: projection
        )
        handler = MCPHandler(project_path=tmp_path, writable=False)

        own = _call(
            handler,
            "element_view",
            {"project_path": str(tmp_path), "element_id": "SRC-196"},
        )["own"]
        expected_plan = {"plan_id": "PLAN-1", "status": "in_progress"}
        if plan_unread_mark is not None:
            expected_plan["unread"] = plan_unread_mark
        assert own["plan"] == expected_plan
        assert [task["task_id"] for task in own["tasks"]] == ["PLAN-1::T1"]

    def test_design_time_text(self, tmp_path: Path) -> None:
        storage = _make_storage(tmp_path)
        storage.write_element(
            Element(
                id="HOST-001",
                aspect="implementation",
                element_type="host",
                title="Production",
                status=ElementStatus.CONFIRMED,
                attributes={"kind": "prod"},
            )
        )
        handler = MCPHandler(project_path=tmp_path, writable=False)

        data = _call(
            handler,
            "element_view",
            {"project_path": str(tmp_path), "element_id": "HOST-001"},
        )
        assert data["available"] is True
        assert data["time"] == "design-time"
        assert data["media"] == "text"
        assert data["title"] == "Production"
        assert data["attributes"]["kind"] == "prod"

    @verifies("CON-094", note="@implements CON-095")
    def test_design_time_text_card_header_fields(self, tmp_path: Path) -> None:
        """"""
        storage = _make_storage(tmp_path)
        storage.write_element(
            Element(
                id="SRC-001",
                aspect="sources",
                element_type="source",
                title="Report",
                status=ElementStatus.DRAFT,
            )
        )
        storage.write_element(
            Element(
                id="HOST-001",
                aspect="implementation",
                element_type="host",
                title="Production",
                status=ElementStatus.CONFIRMED,
                derived_from=["SRC-001"],
            )
        )
        handler = MCPHandler(project_path=tmp_path, writable=False)

        data = _call(
            handler,
            "element_view",
            {"project_path": str(tmp_path), "element_id": "HOST-001"},
        )
        assert data["aspect"] == "implementation"
        assert data["derived_from"] == ["SRC-001"]
        assert data["titles"] == {"SRC-001": "Report"}
        assert data["path"]
        assert "operations" in data["kernel_attributes"]
        assert "last_change" in data
        # The type's declared attributes, labelled from the methodology.
        labels = {f["name"]: f["label"] for f in data["attribute_fields"]}
        assert labels["log_channel"] == "Log channel"
        assert data["tags"] == []
        assert data["relationships"] == {}
        assert len(data["changes"]) <= 3
        assert data["analysis"] is None

    @verifies("CON-096", note="task rows carry number, goal line, run and")
    def test_design_time_text_card_rows(
        self, tmp_path: Path, delivery_card_extension
    ) -> None:
        """
        FIX count; verify results their run; the deploy host and revision."""
        storage = _make_storage(tmp_path)
        storage.write_element(
            Element(
                id="HOST-001",
                aspect="implementation",
                element_type="host",
                title="Production",
                status=ElementStatus.REVIEWED,
                attributes={"acceptance": [{"id": "AC-1"}, {"id": "AC-2"}]},
            )
        )
        writer = JournalWriter(tmp_path)
        el = ["HOST-001"]
        writer.append(
            "plan/applied",
            {
                "plan_id": "PLAN-1",
                "tasks": [
                    {"id": "T1", "goal": "First line\nrest", "ac_ref": "HOST-001#AC-1"},
                    {
                        "id": "T2",
                        "goal": "Second task",
                        "acceptance": ["HOST-001#AC-2"],
                    },
                    {"id": "FIX-1", "goal": "Fix it", "ac_ref": "HOST-001#AC-1"},
                ],
            },
            elements=el,
        )
        writer.append(
            "task/done", {"task_id": "PLAN-1::T1", "role": "coding"}, elements=el
        )
        writer.append("task/failed", {"task_id": "PLAN-1::T2"}, elements=el)
        writer.append(
            "task/verify",
            {"verdict": "unable", "failed_ac": ["HOST-001#AC-2"]},
            run_id="PLAN-1::verify",
            elements=el,
        )
        writer.append(
            "delivery/deploy-coalesced",
            {"environment": "ENV-local", "revision": 3},
            elements=el,
        )
        handler = MCPHandler(project_path=tmp_path, writable=False)

        own = _call(
            handler,
            "element_view",
            {"project_path": str(tmp_path), "element_id": "HOST-001"},
        )["own"]
        t1, t2 = own["tasks"]
        assert (t1["number"], t1["goal"], t1["fix_rounds"]) == ("T1", "First line", 1)
        assert (t1["run_id"], t1["role"]) == ("PLAN-1::T1", "coding")
        assert (t2["number"], t2["goal"], t2["fix_rounds"]) == ("T2", "Second task", 0)
        assert [(v["result"], v["run_id"]) for v in own["verify"]] == [
            ("passed", "PLAN-1::verify"),
            ("unverifiable", "PLAN-1::verify"),
        ]
        assert own["deploy"] == {
            "state": "coalesced",
            "host": "ENV-local",
            "revision": 3,
        }

    def test_design_time_image_not_available(self, tmp_path: Path) -> None:
        storage = _make_storage(tmp_path)
        storage.write_element(
            Element(
                id="HOST-001",
                aspect="implementation",
                element_type="host",
                title="Production",
                status=ElementStatus.CONFIRMED,
            )
        )
        handler = MCPHandler(project_path=tmp_path, writable=False)

        data = _call(
            handler,
            "element_view",
            {
                "project_path": str(tmp_path),
                "element_id": "HOST-001",
                "time": "design-time",
                "media": "image",
            },
        )
        assert data["available"] is False
        assert "reason" in data

    def test_run_time_no_events_gives_reason_not_error(self, tmp_path: Path) -> None:
        storage = _make_storage(tmp_path)
        storage.write_element(
            Element(
                id="HOST-001",
                aspect="implementation",
                element_type="host",
                title="Production",
                status=ElementStatus.CONFIRMED,
            )
        )
        handler = MCPHandler(project_path=tmp_path, writable=False)

        # A zero-length window excludes the element/changed event
        # write_element itself just journaled.
        data = _call(
            handler,
            "element_view",
            {
                "project_path": str(tmp_path),
                "element_id": "HOST-001",
                "time": "run-time",
                "media": "dynamic",
                "window": "0h",
            },
        )
        assert data["available"] is False
        assert "no observations" in data["reason"]

    def test_run_time_text_counts_events_by_kind(self, tmp_path: Path) -> None:
        storage = _make_storage(tmp_path)
        storage.write_element(
            Element(
                id="HOST-001",
                aspect="implementation",
                element_type="host",
                title="Production",
                status=ElementStatus.CONFIRMED,
            )
        )
        writer = JournalWriter(tmp_path)
        writer.append(
            "tool/call", {}, run_id="R1", agent="coding", elements=["HOST-001"]
        )
        writer.append(
            "tool/call", {}, run_id="R1", agent="coding", elements=["HOST-001"]
        )
        handler = MCPHandler(project_path=tmp_path, writable=False)

        data = _call(
            handler,
            "element_view",
            {
                "project_path": str(tmp_path),
                "element_id": "HOST-001",
                "time": "run-time",
                "media": "text",
                "window": "7d",
            },
        )
        assert data["available"] is True
        assert data["event_count"] == 3
        assert data["kind_counts"]["tool/call"] == 2

    def _env(self, tmp_path: Path) -> MCPHandler:
        storage = _make_storage(tmp_path)
        storage.write_element(
            Element(
                id="HOST-001",
                aspect="implementation",
                element_type="host",
                title="Production",
                status=ElementStatus.CONFIRMED,
            )
        )
        return MCPHandler(project_path=tmp_path, writable=False)

    def test_element_view_unavailable_reason(self, tmp_path: Path) -> None:
        handler = self._env(tmp_path)
        data = _call(
            handler,
            "element_view",
            {
                "project_path": str(tmp_path),
                "element_id": "HOST-001",
                "time": "run-time",
                "media": "image",
            },
        )
        assert data["available"] is False
        assert data["reason"]
        assert {"time": "design-time", "media": "text"} in data[
            "available_combinations"
        ]
        assert {"time": "run-time", "media": "text"} in data["available_combinations"]

    def test_element_view_response_bounded(self, tmp_path: Path) -> None:
        handler = self._env(tmp_path)
        writer = JournalWriter(tmp_path)
        for _ in range(1100):
            writer.append(
                "tool/call",
                {"blob": "x" * 1000},
                run_id="R1",
                agent="coding",
                elements=["HOST-001"],
            )
        data = _call(
            handler,
            "element_view",
            {
                "project_path": str(tmp_path),
                "element_id": "HOST-001",
                "time": "run-time",
                "media": "dynamic",
                "window": "7d",
            },
        )
        assert data["available"] is True
        assert len(data["last_events"]) <= 50
        assert all("payload" not in e for e in data["last_events"])
        assert len(json.dumps(data)) <= 64 * 1024

    @verifies("COM-516", note="run-time answers summary first within 200 ms.")
    def test_element_view_runtime_summary(self, tmp_path: Path) -> None:
        """"""
        import time

        handler = self._env(tmp_path)
        writer = JournalWriter(tmp_path)
        for i in range(1100):
            writer.append(
                "tool/call" if i % 2 else "run/started",
                {"blob": "x" * 200},
                run_id="R1",
                agent="coding",
                elements=["HOST-001"],
            )
        args = {
            "project_path": str(tmp_path),
            "element_id": "HOST-001",
            "time": "run-time",
            "media": "text",
            "window": "7d",
        }
        _call(handler, "element_view", args)  # warm the element index
        started = time.perf_counter()
        data = _call(handler, "element_view", args)
        elapsed = time.perf_counter() - started

        assert data["available"] is True
        assert data["kind_counts"]["tool/call"] == 550
        assert data["kind_counts"]["run/started"] == 550
        assert sum(b["count"] for b in data["hour_bins"]) == data["event_count"]
        assert 0 < len(data["last_events"]) <= 50
        assert all("payload" not in e for e in data["last_events"])
        assert elapsed < 0.2, f"element_view took {elapsed:.3f}s, budget is 0.2s"

    def test_element_events_paginated(self, tmp_path: Path) -> None:
        handler = self._env(tmp_path)
        writer = JournalWriter(tmp_path)
        for _ in range(450):
            writer.append("tool/call", {"a": 1}, elements=["HOST-001"])
        args = {"project_path": str(tmp_path), "element_id": "HOST-001", "window": "7d"}
        seen = 0
        cursor = 0
        pages = 0
        while True:
            page = _call(
                handler, "element_events", {**args, "cursor": cursor, "limit": 1000}
            )
            assert page["count"] <= 200
            seen += page["count"]
            pages += 1
            cursor = page["next_cursor"]
            if cursor is None:
                break
        assert pages >= 3
        assert seen >= 450

    def test_unknown_element_is_error(self, tmp_path: Path) -> None:
        _make_storage(tmp_path)
        handler = MCPHandler(project_path=tmp_path, writable=False)
        data = _call_error(
            handler,
            "element_view",
            {"project_path": str(tmp_path), "element_id": "NOPE-1"},
        )
        assert "error" in data


# ======================================================================
# WID-080: card budget, per-card error isolation, one call per card
# ======================================================================


@verifies("WID-080")
class TestElementViewCardBudget:
    """

    A view card fetches its whole aggregate with one ``load_card`` call
    (no per-card scan of the journal or extra round trips), a source that
    doesn't answer surfaces as an error on its own call rather than raising
    or blocking a sibling card's call, and ``tree`` + ``load_card`` stay
    well inside REQ-048's budget with 1,200 elements on the tree.
    """

    @pytest.fixture(autouse=True)
    def _folded_projections(self, monkeypatch):
        """These cards are fed by patched folded states, not the indexed tables."""
        from src.mcp import journal_tools

        monkeypatch.setattr(
            journal_tools, "_read_card_slice_rows", lambda *a, **k: None
        )

    @verifies("STE-060", note="only an absent model element is not-found.")
    def test_load_card_missing_element_is_distinct_from_source_failure(self, tmp_path):
        """"""
        from unittest.mock import Mock

        from src.mcp.journal_tools import load_card

        missing = load_card(
            tmp_path, _make_storage(tmp_path), element_id="HOST-MISSING"
        )
        assert missing == {
            "error": "Element 'HOST-MISSING' not found",
            "error_code": "element_not_found",
        }
        broken_storage = Mock()
        broken_storage.read_element.side_effect = OSError("model unreadable")
        failed = load_card(tmp_path, broken_storage, element_id="HOST-001")
        assert "model unreadable" in failed["error"]
        assert "error_code" not in failed

    @verifies("COM-2850")
    def test_load_card_uses_projections_without_any_journal_query(
        self, tmp_path: Path, bound_project, monkeypatch, plan_unread_mark
    ) -> None:
        from datetime import UTC, datetime

        from src.mcp import journal_tools

        storage = _make_storage(tmp_path)
        storage.write_element(
            Element(
                id="HOST-001",
                aspect="implementation",
                element_type="host",
                title="Projected card",
                status=ElementStatus.CONFIRMED,
                attributes={"acceptance": [{"id": "AC-1"}]},
            )
        )
        now = datetime.now(UTC).isoformat()
        states = {
            "delivery_state": {
                "elements": {"HOST-001": {"plan_id": "P"}},
                "plans": {
                    "P": {
                        "status": "in_progress",
                        "unread": plan_unread_mark,
                        "wbs": {"T1": []},
                        "task_status": {"T1": "done"},
                    }
                },
            },
            "element_versions": {
                "elements": {"HOST-001": {"versions": [{"ts": now, "agent": "coder"}]}}
            },
            "card_details": {
                "plans": {"P": {"T1": {"goal": "Implement card", "fix_rounds": 1}}},
                "attempt_ts": {"P::T1": {"1": now, "2": "2000-01-01T00:00:00+00:00"}},
                "elements": {
                    "HOST-001": {
                        "verify": {
                            "ts": now,
                            "verdict": "pass",
                            "acceptance_results": [
                                {"ref": "HOST-001#AC-1", "passed": True}
                            ],
                        }
                    }
                },
            },
            "task_records": {
                "plan_index": {"P": ["P::T1"]},
                "task_last_ts": {"P::T1": now},
                "task_records": {
                    "P::T1": {
                        "attempts": {
                            "1": {
                                "attempt": 1,
                                "role": "coder",
                                "run_id": "R",
                                "cost_usd": 0.25,
                                "tokens": 100,
                            },
                            "2": {
                                "attempt": 2,
                                "role": "coder",
                                "cost_usd": 99,
                                "tokens": 999,
                            },
                        }
                    }
                },
            },
        }
        monkeypatch.setattr(journal_tools, "get_merged_projections", lambda: states)
        monkeypatch.setattr(
            journal_tools,
            "projection_get",
            lambda _path, key, **_kwargs: {"state": states[key]},
        )

        def forbidden(*args, **kwargs):
            raise AssertionError("a card must not query journal events")

        monkeypatch.setattr(journal_tools, "journal_query", forbidden)
        card = journal_tools.load_card(tmp_path, storage, element_id="HOST-001")
        expected_plan = {"plan_id": "P", "status": "in_progress"}
        if plan_unread_mark is not None:
            expected_plan["unread"] = plan_unread_mark
        assert card["own"]["plan"] == expected_plan
        assert card["own"]["tasks"][0]["goal"] == "Implement card"
        assert card["own"]["verify"][0]["result"] == "passed"
        assert card["last_change"] == {"ts": now, "agent": "coder"}
        assert card["economics"] == {"cost_usd": 0.25, "tokens": 100}

        def without_task_records(_path, *, key, **_kwargs):
            if key == "task_records":
                raise OSError("task records unavailable")
            return {"state": states[key]}

        monkeypatch.setattr(journal_tools, "projection_get", without_task_records)
        partial = journal_tools.load_card(tmp_path, storage, element_id="HOST-001")
        assert partial["part_errors"] == {"task_records": "task records unavailable"}
        assert partial["title"] == card["title"]
        assert partial["last_change"] == card["last_change"]
        assert partial["own"]["verify"] == card["own"]["verify"]
        assert partial["own"]["tasks"][0]["goal"] == "Implement card"

        monkeypatch.setattr(
            journal_tools,
            "projection_get",
            lambda _path, key, **_kwargs: {"error": "unavailable"},
        )
        assert (
            "element_versions"
            in journal_tools.load_card(tmp_path, storage, element_id="HOST-001")[
                "part_errors"
            ]
        )

    @pytest.mark.parametrize(
        "source", ["element_versions", "card_details", "task_records", "delivery_state"]
    )
    def test_load_card_names_a_projection_that_raises(
        self, tmp_path, monkeypatch, source
    ):
        from src.mcp import journal_tools

        storage = _make_storage(tmp_path)
        storage.write_element(
            Element(
                id="HOST-001",
                aspect="implementation",
                element_type="host",
                title="Projected card",
                status=ElementStatus.CONFIRMED,
            )
        )
        monkeypatch.setattr(
            journal_tools,
            "get_merged_projections",
            lambda: {"delivery_state": object()},
        )

        def read_state(_path, *, key, **_kwargs):
            if key == source:
                raise OSError("projection storage unavailable")
            return {"state": {}}

        monkeypatch.setattr(journal_tools, "projection_get", read_state)
        card = journal_tools.load_card(tmp_path, storage, element_id="HOST-001")
        assert "error" not in card
        assert card["available"] is True
        assert card["title"] == "Projected card"
        assert card["part_errors"] == {source: "projection storage unavailable"}

    @pytest.mark.parametrize("archived_source", [False, True])
    def test_load_card_batches_related_metadata_and_keeps_archived_provenance(
        self, tmp_path, monkeypatch, archived_source
    ):
        from unittest.mock import Mock

        from src.mcp import journal_tools
        from src.storage.models import RelationshipEntry

        storage = _make_storage(tmp_path)
        analysis = {"analyst": "analyst", "ts": "2026-10-24T12:00:00Z"}
        storage.write_element(
            Element(
                id="SRC-001",
                aspect="sources",
                element_type="source",
                title="Source",
                attributes={"analysis": analysis},
            )
        )
        storage.write_element(
            Element(
                id="HOST-CHILD",
                aspect="implementation",
                element_type="host",
                title="Child",
            )
        )
        storage.write_element(
            Element(
                id="HOST-001",
                aspect="implementation",
                element_type="host",
                title="Parent",
                children=["HOST-CHILD"],
                derived_from=["SRC-001"],
                relationships={
                    "uses": [RelationshipEntry(role="uses", target="HOST-CHILD")]
                },
            )
        )
        if archived_source:
            archive = tmp_path / ".spec-editor" / "archive" / "sources" / "2026-10"
            archive.mkdir(parents=True)
            (tmp_path / "aspects" / storage.get_element_path("SRC-001")).rename(
                archive / "SRC-001.md"
            )
            storage = FilesystemStorage(tmp_path)

        read_element = Mock(wraps=storage.read_element)
        summaries = Mock(wraps=storage.get_summaries)
        monkeypatch.setattr(storage, "read_element", read_element)
        monkeypatch.setattr(storage, "get_summaries", summaries)
        monkeypatch.setattr(
            journal_tools, "projection_get", lambda _path, key, **_kwargs: {"state": {}}
        )
        card = journal_tools.load_card(tmp_path, storage, element_id="HOST-001")

        assert card["titles"] == {"SRC-001": "Source", "HOST-CHILD": "Child"}
        assert card["analysis"] == {"source": "SRC-001", **analysis}
        assert card["relationships"]["uses"][0]["target"] == "HOST-CHILD"
        summaries.assert_called_once()  # COM-2127: by key, never list_all
        assert [call.args[0] for call in read_element.call_args_list] == (
            ["HOST-001", "SRC-001"] if archived_source else ["HOST-001"]
        )

    def test_load_card_names_failed_summary_batch_without_blocking_another_card(
        self, tmp_path, monkeypatch
    ):
        from src.mcp import journal_tools

        storage = _make_storage(tmp_path)
        for eid, children in [("HOST-001", ["HOST-CHILD"]), ("HOST-CHILD", [])]:
            storage.write_element(
                Element(
                    id=eid,
                    aspect="implementation",
                    element_type="host",
                    title=eid,
                    children=children,
                )
            )
        monkeypatch.setattr(
            journal_tools, "projection_get", lambda _path, key, **_kwargs: {"state": {}}
        )

        def unavailable():
            raise OSError("summary batch unavailable")

        monkeypatch.setattr(storage, "get_summaries", lambda _ids: unavailable())
        failed = journal_tools.load_card(tmp_path, storage, element_id="HOST-001")
        assert "error" not in failed
        assert failed["title"] == "HOST-001"
        assert failed["part_errors"] == {"header": "summary batch unavailable"}
        assert (
            journal_tools.load_card(tmp_path, storage, element_id="HOST-CHILD")[
                "available"
            ]
            is True
        )

    def test_load_card_card_budget_one_call_returns_whole_aggregate(
        self, tmp_path: Path, bound_project
    ) -> None:
        storage = _make_storage(tmp_path)
        storage.write_element(
            Element(
                id="HOST-001",
                aspect="implementation",
                element_type="host",
                title="Production",
                status=ElementStatus.CONFIRMED,
                attributes={"kind": "prod"},
            )
        )
        read_calls = []
        original_read = FilesystemStorage.read_element

        def _counting_read(self, element_id: str):
            read_calls.append(element_id)
            return original_read(self, element_id)

        FilesystemStorage.read_element = _counting_read
        try:
            handler = MCPHandler(project_path=tmp_path, writable=False)
            data = _call(
                handler,
                "load_card",
                {"project_path": str(tmp_path), "element_id": "HOST-001"},
            )
        finally:
            FilesystemStorage.read_element = original_read

        assert read_calls == ["HOST-001"]
        assert data["available"] is True
        for key in (
            "title",
            "status",
            "content",
            "attributes",
            "acceptance",
            "relationships",
        ):
            assert key in data

    @verifies("WID-080", note="a failed card call leaves other cards usable.")
    def test_load_card_card_budget_unanswered_source_errors_alone(
        self, tmp_path: Path, bound_project
    ) -> None:
        """"""
        storage = _make_storage(tmp_path)
        storage.write_element(
            Element(
                id="HOST-001",
                aspect="implementation",
                element_type="host",
                title="Production",
                status=ElementStatus.CONFIRMED,
            )
        )
        handler = MCPHandler(project_path=tmp_path, writable=False)

        failed = handler.handle_request(
            "tools/call",
            {
                "name": "load_card",
                "arguments": {
                    "project_path": str(tmp_path),
                    "element_id": "MISSING-1",
                },
            },
        )
        assert failed["isError"] is True
        broken = json.loads(failed["content"][0]["text"])
        assert broken["error"] == "Element 'MISSING-1' not found"
        assert broken["error_code"] == "element_not_found"

        ok = _call(
            handler,
            "load_card",
            {"project_path": str(tmp_path), "element_id": "HOST-001"},
        )
        assert "error" not in ok
        assert ok["available"] is True

    def test_load_card_card_budget_tree_and_card_under_1500ms_at_1200_elements(
        self, tmp_path: Path, bound_project, monkeypatch, record_property
    ) -> None:
        storage = _make_storage(tmp_path)
        with storage.batch_write():
            for i in range(1200):
                storage.write_element(
                    Element(
                        id=f"HOST-{i:04d}",
                        aspect="implementation",
                        element_type="host",
                        title=f"Environment {i}",
                        status=ElementStatus.CONFIRMED,
                        attributes={"kind": "prod"},
                        children=[f"HOST-{child:04d}" for child in range(1, 1200)]
                        if i == 0
                        else [],
                    )
                )
        handler = MCPHandler(project_path=tmp_path, writable=False)

        # A wide lineage must use the resident summaries too: reading every
        # child's Markdown here hides an N+1 path behind the one MCP call.
        from unittest.mock import Mock

        read_element = Mock(wraps=FilesystemStorage.read_element)
        monkeypatch.setattr(
            FilesystemStorage, "read_element", lambda self, eid: read_element(self, eid)
        )

        import time
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event

        # Keep invalidating the real projection caches while reading, as
        # pipeline task completions do. A quiet-journal cache hit alone is
        # insufficient evidence for the interactive call budget.
        writer = JournalWriter(tmp_path)
        stop = Event()
        ready = Event()

        def task_events():
            attempt = 0
            while not stop.is_set():
                attempt += 1
                writer.append(
                    "task/done",
                    {
                        "task_id": "PLAN-HOST-0000::T1",
                        "attempt": attempt,
                        "role": "coder",
                    },
                    elements=["HOST-0000"],
                )
                ready.set()
                stop.wait(0.1)
            return attempt

        with ThreadPoolExecutor(max_workers=1) as executor:
            activity = executor.submit(task_events)
            try:
                assert ready.wait(5), "journal activity did not start"
                start = time.monotonic()
                tree_data = _call(handler, "tree", {"project_path": str(tmp_path)})
                read_element.reset_mock()
                card_start = time.monotonic()
                card_data = _call(
                    handler,
                    "load_card",
                    {"project_path": str(tmp_path), "element_id": "HOST-0000"},
                )
                card_elapsed = time.monotonic() - card_start
                elapsed = time.monotonic() - start
                assert [call.args[1] for call in read_element.call_args_list] == [
                    "HOST-0000"
                ]
                samples = [card_elapsed]
                for _ in range(5):
                    stop.wait(0.1)
                    card_start = time.monotonic()
                    refreshed = _call(
                        handler,
                        "load_card",
                        {
                            "project_path": str(tmp_path),
                            "element_id": "HOST-0000",
                        },
                    )
                    samples.append(time.monotonic() - card_start)
                    assert refreshed["available"] is True
            finally:
                stop.set()
                written = activity.result(timeout=5)

        assert "error" not in tree_data
        assert card_data["available"] is True
        assert len(card_data["titles"]) == 1199
        assert card_data["titles"]["HOST-1199"] == "Environment 1199"
        assert written >= 5
        record_property("load_card_max_ms", round(max(samples) * 1000, 2))
        record_property("tree_and_card_ms", round(elapsed * 1000, 2))
        record_property("concurrent_journal_events", written)
        assert max(samples) < 0.2, (
            f"load_card took {max(samples):.3f}s, budget is 200ms"
        )
        assert elapsed < 1.5, f"tree + card took {elapsed:.3f}s, budget is 1.5s"


# ======================================================================
# runtime_summary (COM-516)
# ======================================================================


class TestRuntimeSummary:
    def test_runtime_summary_counts_events_by_kind_over_subtree(
        self, tmp_path: Path
    ) -> None:
        storage = _make_storage(tmp_path)
        storage.write_element(
            Element(
                id="HOST-001",
                aspect="implementation",
                element_type="host",
                title="Production",
                status=ElementStatus.CONFIRMED,
            )
        )
        writer = JournalWriter(tmp_path)
        writer.append(
            "run/started", {}, run_id="R1", agent="coding", elements=["HOST-001"]
        )
        writer.append(
            "check/passed", {}, run_id="R1", agent="coding", elements=["HOST-001"]
        )
        writer.append(
            "run/failed", {}, run_id="R1", agent="coding", elements=["HOST-001"]
        )
        handler = MCPHandler(project_path=tmp_path, writable=False)

        data = _call(
            handler,
            "runtime_summary",
            {"project_path": str(tmp_path), "element_id": "HOST-001", "window": "7d"},
        )
        assert data["element_id"] == "HOST-001"
        assert data["run_count"] == 1
        assert data["check_count"] == 1
        assert data["failure_count"] == 1
        assert len(data["last_events"]) == 4

    @verifies("COM-516", note="subtree events from the element index, summary first.")
    def test_runtime_summary_from_index_within_budget(self, tmp_path: Path) -> None:
        """"""
        import time

        storage = _make_storage(tmp_path)
        storage.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Parent",
                status=ElementStatus.CONFIRMED,
                children=["COM-001"],
            )
        )
        storage.write_element(
            Element(
                id="COM-001",
                aspect="modules",
                element_type="component",
                title="Child",
                status=ElementStatus.CONFIRMED,
                parent="MOD-001",
            )
        )
        writer = JournalWriter(tmp_path)
        for _ in range(1100):
            writer.append("tool/call", {"blob": "x" * 200}, elements=["OTHER-1"])
        for _ in range(5):
            writer.append("run/failed", {"blob": "y"}, elements=["COM-001"])
        handler = MCPHandler(project_path=tmp_path, writable=False)
        args = {"project_path": str(tmp_path), "element_id": "MOD-001", "window": "7d"}

        _call(handler, "runtime_summary", args)  # warm the element index
        started = time.perf_counter()
        data = _call(handler, "runtime_summary", args)
        elapsed = time.perf_counter() - started

        assert data["failure_count"] == 5
        assert data["kind_counts"]["run/failed"] == 5
        assert "tool/call" not in data["kind_counts"]
        keys = list(data)
        assert keys.index("kind_counts") < keys.index("last_events")
        assert all("payload" not in e for e in data["last_events"])
        assert elapsed < 0.2, f"runtime_summary took {elapsed:.3f}s, budget is 0.2s"

    def test_runtime_summary_unknown_element_is_error(self, tmp_path: Path) -> None:
        _make_storage(tmp_path)
        handler = MCPHandler(project_path=tmp_path, writable=False)
        data = _call_error(
            handler,
            "runtime_summary",
            {"project_path": str(tmp_path), "element_id": "NOPE-1"},
        )
        assert "error" in data


# ======================================================================
# inbox (COM-516)
# ======================================================================


class TestInbox:
    def test_inbox_for_role_filters_to_that_agent(self, tmp_path: Path) -> None:
        from src.agents.questions import QuestionList

        _make_storage(tmp_path)
        ql = QuestionList(tmp_path)
        ql.ask(
            "coding",
            "Which format?",
            ["yes", "no"],
            category="product",
            audience="team",
        )
        ql.ask(
            "review",
            "Approve this?",
            ["yes", "no"],
            category="product",
            audience="team",
        )
        handler = MCPHandler(project_path=tmp_path, writable=False)

        data = _call(
            handler, "inbox", {"project_path": str(tmp_path), "for_role": "coding"}
        )
        assert data["count"] == 1
        assert data["questions"][0]["agent"] == "coding"

    def test_inbox_for_role_operator_returns_all_open_questions(
        self, tmp_path: Path
    ) -> None:
        from src.agents.questions import QuestionList

        _make_storage(tmp_path)
        ql = QuestionList(tmp_path)
        ql.ask(
            "coding",
            "Which format?",
            ["yes", "no"],
            category="product",
            audience="team",
        )
        ql.ask(
            "review",
            "Approve this?",
            ["yes", "no"],
            category="product",
            audience="team",
        )
        handler = MCPHandler(project_path=tmp_path, writable=False)

        data = _call(
            handler, "inbox", {"project_path": str(tmp_path), "for_role": "operator"}
        )
        assert data["count"] == 0  # SRC-779: team questions are not in the Inbox

    @verifies("COM-1012", note="per-audience counts equal the items' open totals.")
    def test_inbox_items_carry_audience(self, tmp_path: Path) -> None:
        """"""
        from src.agents.questions import QuestionList

        _make_storage(tmp_path)
        ql = QuestionList(tmp_path)
        ql.ask("analyst", "Which pricing plan?", ["a", "b"], audience="owner")
        ql.ask("analyst", "Which storage?", ["x", "y"], audience="owner")
        ql.ask("coding", "Which format?", ["yes", "no"], audience="team")
        handler = MCPHandler(project_path=tmp_path, writable=False)

        data = _call(handler, "inbox", {"project_path": str(tmp_path)})
        items = data["questions"]
        assert all(q["audience"] in ("owner", "team") for q in items)
        open_by = {
            a: sum(1 for q in items if q["status"] == "open" and q["audience"] == a)
            for a in ("owner", "team")
        }
        assert (data["open_count_owner"], data["open_count_team"]) == (2, 1)
        assert open_by == {"owner": 2, "team": 0}  # SRC-779

    @verifies(
        "COM-1828",
        note="handled by the element id (context or text prefix), never by source.",
    )
    def test_inbox_handled_live_fixture(self, tmp_path: Path, monkeypatch) -> None:
        """"""
        from src.agents.questions import QuestionList
        from src.mcp.journal_tools import _question_element_id

        _make_storage(tmp_path)
        ql = QuestionList(tmp_path)
        q1 = ql.ask(
            "analysis-coordinator",
            "[team:analysis][SRC-9] decide?",
            ["a", "b"],
            audience="owner",
            source="analysis-coordinator",
        )
        q2 = ql.ask(
            "analysis-coordinator",
            "plain text?",
            ["a", "b"],
            audience="owner",
            context={"source_id": "SRC-9"},
        )
        assert _question_element_id(q1) == _question_element_id(q2) == "SRC-9"
        handler = MCPHandler(project_path=tmp_path, writable=False)
        data = _call(handler, "inbox", {"project_path": str(tmp_path)})
        assert (
            data["open_count"] == data["open_count_owner"] == 2
        )  # SRC-9 unknown: open
        monkeypatch.setattr(
            "src.mcp.journal_tools._settled_sources", lambda _p, ids: set(ids)
        )
        data = _call(handler, "inbox", {"project_path": str(tmp_path)})
        assert data["open_count"] == data["open_count_owner"] == 0
        assert data["questions"] == []
        data = _call(
            handler, "inbox", {"project_path": str(tmp_path), "include_handled": True}
        )
        assert [q.get("handled") for q in data["questions"]] == [True, True]

    @verifies(
        "COM-1862",
        note="open_count equals the default list: reports and agent-closed rows are handled.",
    )
    def test_inbox_handled_live_fixture_801(self, tmp_path: Path) -> None:
        """"""
        from src.agents.questions import QuestionList

        _make_storage(tmp_path)
        ql = QuestionList(tmp_path)
        ql.ask("a", "report only", ["ok"], audience="owner")
        ql.ask(
            "a",
            "superseded alarm",
            ["x", "y"],
            audience="owner",
            context={"superseded": True},
        )
        ql.ask("a", "real decision", ["x", "y"], audience="owner")
        handler = MCPHandler(project_path=tmp_path, writable=False)
        data = _call(
            handler, "inbox", {"project_path": str(tmp_path), "include_handled": True}
        )
        unhandled = [q for q in data["questions"] if not q.get("handled")]
        assert data["open_count"] == len(unhandled) == 1

    @verifies("COM-1012", note="``open_count`` equals owner + team counts.")
    def test_inbox_open_count_is_total_of_audiences(self, tmp_path: Path) -> None:
        """"""
        from src.agents.questions import QuestionList

        _make_storage(tmp_path)
        ql = QuestionList(tmp_path)
        for i in range(2):
            ql.ask("analyst", f"Owner question {i}?", ["yes", "no"], audience="owner")
        for i in range(5):
            ql.ask("coding", f"Team question {i}?", ["yes", "no"], audience="team")
        handler = MCPHandler(project_path=tmp_path, writable=False)

        data = _call(handler, "inbox", {"project_path": str(tmp_path)})
        assert data["open_count_owner"] == 2
        assert data["open_count_team"] == 5
        assert data["open_count"] == 2  # SRC-779: badge counts only the owner's Inbox

    @verifies("COM-1012", note="integer counts at the top level; every item's")
    def test_inbox_response_shape_per_audience(
        self, tmp_path: Path, bound_project
    ) -> None:
        """
        ``audience`` is exactly ``owner`` or ``team``."""
        from src.agents.questions import QuestionList

        _make_storage(tmp_path)
        ql = QuestionList(tmp_path)
        ql.ask("analyst", "Which pricing plan?", ["yes", "no"], audience="owner")
        ql.ask("coding", "Which format?", ["yes", "no"], audience="team")
        answered = ql.ask("coding", "Retry the plan?", ["yes", "no"], audience="team")
        ql.answer(answered.id, "yes")
        handler = MCPHandler(project_path=tmp_path, writable=False)

        data = _call(handler, "inbox", {"project_path": str(tmp_path)})
        for key in ("open_count", "open_count_owner", "open_count_team"):
            assert type(data[key]) is int and data[key] >= 0
        assert (data["open_count_owner"], data["open_count_team"]) == (1, 1)
        assert data["questions"]
        assert all(q["audience"] in ("owner", "team") for q in data["questions"])

    def test_inbox_include_team_returns_team_without_changing_owner_counts(
        self, tmp_path: Path, bound_project
    ) -> None:
        """``include_team=True`` exposes team questions for the UI chip while
        keeping ``open_count`` and ``open_count_owner`` strictly owner-scoped."""
        from src.agents.questions import QuestionList

        _make_storage(tmp_path)
        ql = QuestionList(tmp_path)
        ql.ask("analyst", "Which pricing plan?", ["yes", "no"], audience="owner")
        ql.ask("coding", "Technical team question?", ["yes", "no"], audience="team")
        handler = MCPHandler(project_path=tmp_path, writable=False)

        default_data = _call(handler, "inbox", {"project_path": str(tmp_path)})
        assert default_data["open_count"] == default_data["open_count_owner"] == 1
        assert default_data["open_count_team"] == 1
        assert [q["audience"] for q in default_data["questions"]] == ["owner"]

        with_team = _call(
            handler, "inbox", {"project_path": str(tmp_path), "include_team": True}
        )
        assert with_team["open_count"] == with_team["open_count_owner"] == 1
        assert with_team["open_count_team"] == 1
        assert sorted(q["audience"] for q in with_team["questions"]) == [
            "owner",
            "team",
        ]


# ======================================================================
# Incremental projection refresh (COM-377) and projection-served
# journal summaries (COM-378)
# ======================================================================


class _ReadSpy:
    """Records every ``JournalReader.iter_events`` call and how many events
    each one actually yielded — the journal read a projection call pays for.
    """

    def __init__(self, monkeypatch, project_path: Path | None = None) -> None:
        from src.journal.reader import JournalReader

        self.calls: list[int | None] = []
        self.events_read = 0
        original = JournalReader.iter_events
        spy = self
        target = project_path.resolve() if project_path is not None else None

        def _iter_events(reader, **kwargs):
            matching = target is None or reader._project_path.resolve() == target
            if matching:
                spy.calls.append(kwargs.get("min_seq"))
            for event in original(reader, **kwargs):
                if matching:
                    spy.events_read += 1
                yield event

        monkeypatch.setattr(JournalReader, "iter_events", _iter_events)

    def reset(self) -> None:
        self.calls.clear()
        self.events_read = 0


def _append_task_events(project_path: Path, start: int, n: int) -> int:
    """Append ``n`` task attempt events (folded by ``task_records``) plus an
    ``element/changed`` per attempt; returns the journal's last seq."""
    from src.storage.content_store import ContentStore

    blobs = ContentStore(project_path)
    writer = JournalWriter(project_path)
    event = None
    for i in range(start, start + n):
        writer.append(
            "run/started",
            {"task_id": f"T-{i}", "attempt": 1, "role": "coding"},
        )
        event = writer.append(
            "element/changed",
            {
                "element_id": f"COM-{i}",
                "action": "update",
                "copy": "blue",
                "after_hash": blobs.put(f"task {i}"),
            },
        )
    return event.seq


def _full_rebuild(project_path: Path, key: str) -> dict:
    from src.journal.projections import PROJECTIONS, apply
    from src.journal.reader import JournalReader

    projection = PROJECTIONS[key]
    state = apply(
        projection,
        JournalReader(project_path).iter_events(),  # the store: COM-556
        projection.initial(),
    )
    return json.loads(json.dumps(state))


@verifies("COM-377")
class TestIncrementalProjectionRefresh:
    """"""

    @verifies("COM-377", note="#AC-2 — refresh_projection: unchanged seq reads")
    def test_projection_refresh_reads_only_tail(self, tmp_path: Path, monkeypatch):
        """
        no journal; appended events are folded from the tail only; the
        result equals a full rebuild."""
        from src.journal.projections import get_projection, restore_to_journal_head

        _make_storage(tmp_path)
        _append_task_events(tmp_path, 0, 50)
        # first build: a read saves nothing (COM-2690), the writer does
        restore_to_journal_head(tmp_path)

        spy = _ReadSpy(monkeypatch, tmp_path)
        get_projection(tmp_path, "element_versions")
        assert spy.calls == []
        assert spy.events_read == 0

        spy.reset()
        last_seq = _append_task_events(tmp_path, 50, 2)
        state = get_projection(tmp_path, "element_versions")
        assert spy.events_read == 4
        assert all(min_seq is not None and min_seq > 1 for min_seq in spy.calls)
        assert state["last_seq"] == last_seq

        monkeypatch.undo()
        assert json.loads(json.dumps(state)) == _full_rebuild(
            tmp_path, "element_versions"
        )


@verifies("COM-378", note="economy_get, delivery_status and gates_pending")
class TestJournalSummariesFromProjections:
    """
    (plugin-owned) answer through the core projection read path
    (``get_projection`` behind ``projection_get``'s seq memo); list_tasks
    answers from the task projection (``task_records``)."""

    @verifies("COM-378", note="#AC-4 — repeated calls on an unchanged journal")
    def test_economy_get_delivery_status_gates_pending_answer_from_projection(
        self, tmp_path: Path, monkeypatch
    ):
        """
        read nothing; after appends only the tail is read; the result equals
        a full rebuild."""
        from src.journal.projections import restore_to_journal_head
        from src.mcp.journal_tools import projection_get

        _make_storage(tmp_path)
        _append_task_events(tmp_path, 0, 50)
        restore_to_journal_head(tmp_path)  # the writer's save (COM-2690)
        for key in ("run_metrics", "task_records", "element_versions"):
            assert "error" not in projection_get(tmp_path, key=key)

        spy = _ReadSpy(monkeypatch, tmp_path)
        for key in ("run_metrics", "task_records", "element_versions"):
            projection_get(tmp_path, key=key)
            projection_get(tmp_path, key=key)
        assert spy.calls == []
        assert spy.events_read == 0

        _append_task_events(tmp_path, 50, 3)
        for key in ("run_metrics", "task_records", "element_versions"):
            spy.reset()
            result = projection_get(tmp_path, key=key)
            assert spy.events_read == 6, key
            assert all(m is not None and m > 1 for m in spy.calls), key
            rebuilt = _full_rebuild(tmp_path, key)
            assert json.loads(json.dumps(result["state"])) == rebuilt, key

    @verifies("COM-378", note="#AC-5 — list_tasks' source, the task")
    def test_list_tasks_answers_from_task_projection(self, tmp_path: Path, monkeypatch):
        """
        projection, never reads the full journal on a call: the number of
        records read is set by the new tail only, whatever the journal size."""
        from src.journal.projections import restore_to_journal_head
        from src.journal.projections.task_records import stored_records
        from src.mcp.journal_tools import projection_get

        _make_storage(tmp_path)
        _append_task_events(tmp_path, 0, 200)
        restore_to_journal_head(tmp_path)  # the writer's save (COM-2690)
        projection_get(tmp_path, key="task_records")

        spy = _ReadSpy(monkeypatch, tmp_path)
        assert projection_get(tmp_path, key="task_records")["last_seq"] > 0
        assert spy.events_read == 0

        reads = []
        for start in (200, 1000):
            _append_task_events(tmp_path, start, 5)
            spy.reset()
            state = projection_get(tmp_path, key="task_records")["state"]
            reads.append(spy.events_read)
            restore_to_journal_head(tmp_path)  # the writer catches up
        assert reads == [10, 10]
        task_ids = {record.task_id for record in stored_records(state)}
        assert {"T-0", "T-199", "T-204", "T-1004"} <= task_ids
        assert len(task_ids) == 210

    @verifies("COM-378", note="#AC-7 — economy_get's record walk")
    def test_economy_get_bounds_records_by_window_and_caches_until_seq(
        self, tmp_path: Path, monkeypatch
    ):
        """
        (``records_in_window`` under ``task_records_snapshot``) validates only
        the records of tasks inside the window, found through the plan/task
        index; an unchanged task-record seq hands back the cached snapshot,
        a new event rebuilds it."""
        from datetime import UTC, datetime, timedelta

        from src.journal.projections.task_records import (
            records_in_window,
            task_records_snapshot,
        )
        from src.task_data.task_record import TaskRecord

        _make_storage(tmp_path)
        now = datetime.now(UTC)
        recent = (now - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        window = (now - timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%SZ")
        (tmp_path / "project.yaml").write_text("key: t\n", encoding="utf-8")
        writer = JournalWriter(tmp_path)
        for i in range(30):
            writer.append(
                "run/started",
                {"task_id": f"P-old::T-{i}", "attempt": 1, "role": "coding"},
                ts="2026-01-01T00:00:00Z",
            )
        for i in range(3):
            writer.append(
                "run/started",
                {"task_id": f"P-new::T-{i}", "attempt": 1, "role": "coding"},
                ts=recent,
            )

        walked = []
        original = TaskRecord.model_validate.__func__

        def _counting(cls, *args, **kwargs):
            walked.append(1)
            return original(cls, *args, **kwargs)

        builds = []

        def _build(state):
            builds.append(state["last_seq"])
            walked.clear()
            monkeypatch.setattr(TaskRecord, "model_validate", classmethod(_counting))
            try:
                return records_in_window(state, window)
            finally:
                monkeypatch.undo()

        first = task_records_snapshot(tmp_path, "economy_get:7", _build)
        assert {r.task_id for r in first} == {f"P-new::T-{i}" for i in range(3)}
        assert len(walked) == 3

        assert task_records_snapshot(tmp_path, "economy_get:7", _build) is first
        assert len(builds) == 1

        writer.append(
            "run/started",
            {"task_id": "P-new::T-9", "attempt": 1, "role": "coding"},
            ts=recent,
        )
        rebuilt = task_records_snapshot(tmp_path, "economy_get:7", _build)
        assert len(builds) == 2 and builds[1] > builds[0]
        assert len(rebuilt) == 4 and len(walked) == 4

    @verifies("COM-378", note="#AC-8 — once economy_get has loaded the")
    def test_pool_records_get_and_agent_health_reuse_loaded_projections(
        self, tmp_path: Path, monkeypatch
    ):
        """
        task-record projection (and agent_health its ``agent_stats``),
        pool_records_get's records (``task_record_store``) and agent_health
        load no projection again."""
        import src.journal.projections as projections
        from src.journal.projections import ElementVersionsProjection, load_projection
        from src.journal.projections.cache import ProjectionCache
        from src.journal.projections.task_records import task_record_store
        from src.mcp.registry_tools import agent_health

        class _AgentStats(ElementVersionsProjection):
            key = "agent_stats"

        merged = projections.get_merged_projections
        monkeypatch.setattr(
            projections,
            "get_merged_projections",
            lambda: {**merged(), "agent_stats": _AgentStats()},
        )
        _make_storage(tmp_path)
        _append_task_events(tmp_path, 0, 20)

        # Avoid slow-read journal writes on contended CI runners during or
        # between warm-up reads (which would advance last_seq and force a reload).
        monkeypatch.setattr(
            projections, "report_slow_projection_read", lambda *_a, **_k: False
        )
        load_projection(tmp_path, "task_records")  # economy_get's load
        agent_health(tmp_path)

        loads = []
        original = ProjectionCache.get

        def _spy(cache, projection, reader, *args, **kwargs):
            if Path(cache._project_path).resolve() == tmp_path.resolve():
                loads.append(projection.key)
            return original(cache, projection, reader, *args, **kwargs)

        monkeypatch.setattr(ProjectionCache, "get", _spy)
        assert len(task_record_store(tmp_path).records()) == 20
        assert "agents" in agent_health(tmp_path)
        assert loads == []

    @verifies("REQ-099", note="SRC-BUG-732 A2: a sweep cycle held for 10 s")
    def test_screen_call_answers_within_1s_while_sweep_cycle_is_held(
        self, tmp_path: Path, bound_project
    ):
        """
        (journaling as it goes) does not delay a concurrent pool_records_get
        read beyond 1 s."""
        import threading
        import time

        from src.journal.projections import load_projection
        from src.journal.projections.task_records import task_record_store

        _make_storage(tmp_path)
        _append_task_events(tmp_path, 0, 20)
        load_projection(tmp_path, "task_records")  # warm, as on the live server

        release = threading.Event()
        started = threading.Event()

        def _sweep_cycle() -> None:
            writer = JournalWriter(tmp_path)
            started.set()
            deadline = time.monotonic() + 10.0  # the held cycle
            i = 1000
            while not release.is_set() and time.monotonic() < deadline:
                writer.append(
                    "run/started", {"task_id": f"T-{i}", "attempt": 1, "role": "coding"}
                )
                i += 1
                release.wait(0.05)

        sweep = threading.Thread(target=_sweep_cycle, daemon=True)
        sweep.start()
        try:
            assert started.wait(2.0)
            for _ in range(3):
                t0 = time.monotonic()
                records = task_record_store(
                    tmp_path
                ).records()  # pool_records_get's read
                elapsed = time.monotonic() - t0
                assert len(records) >= 20
                assert elapsed < 1.0, (
                    f"screen read took {elapsed:.2f}s behind a held sweep"
                )
                release.wait(0.2)
        finally:
            release.set()
            sweep.join(5.0)


# ======================================================================
# delivery_board: core lanes without the plugin, element subtree (COM-896,
# COM-516)
# ======================================================================


def _board_element(
    storage: FilesystemStorage,
    element_id: str,
    status: ElementStatus,
    *,
    parent: str | None = None,
    children: list[str] | None = None,
) -> None:
    storage.write_element(
        Element(
            id=element_id,
            aspect="sources",
            element_type="source",
            title=element_id,
            status=status,
            parent=parent,
            children=children or [],
        )
    )


def _board_rows(board: dict) -> dict[str, str]:
    return {
        row["element"]: lane["lane"] for lane in board["lanes"] for row in lane["rows"]
    }


def _set_delivery_plugin(monkeypatch, loaded: bool) -> None:
    from src.extensions import registry
    from src.extensions.points import DeliveryPoint, NullExtension

    registered = {"delivery": NullExtension(DeliveryPoint)} if loaded else {}
    monkeypatch.setattr(registry, "_registered", registered)
    monkeypatch.setattr(registry, "_discovery_attempted", True)


@verifies("COM-896", note="#AC-1 — without the delivery plugin one call returns")
def test_delivery_board_core_lanes_without_plugin(
    tmp_path: Path, bound_project, monkeypatch
):
    """
    rows in the analysis, manager and owner lanes from core data; with it the
    coding, testing and devops lanes are added."""
    from src.agents.questions import QuestionList

    storage = _make_storage(tmp_path)
    _board_element(storage, "IMP-DRAFT", ElementStatus.DRAFT)
    _board_element(storage, "IMP-BLOCKED", ElementStatus.BLOCKED)
    _board_element(storage, "IMP-DONE", ElementStatus.CONFIRMED)
    QuestionList(tmp_path).ask(
        "operator", "Which stand?", ["yes", "no"], source="IMP-ASK", audience="team"
    )
    handler = MCPHandler(project_path=tmp_path, writable=False)

    _set_delivery_plugin(monkeypatch, loaded=False)
    board = _call(handler, "delivery_board", {"window": "24h"})
    lanes = [lane["lane"] for lane in board["lanes"]]
    assert {"analysis", "manager", "owner"} <= set(lanes)
    assert not {"coding", "testing", "devops"} & set(lanes)
    assert board["available"] is True
    rows = _board_rows(board)
    assert rows["IMP-DRAFT"] == "analysis"
    assert rows["IMP-BLOCKED"] == "manager"
    assert rows["IMP-ASK"] == "owner"
    assert "IMP-DONE" not in rows

    _set_delivery_plugin(monkeypatch, loaded=True)
    board = _call(handler, "delivery_board", {"window": "24h"})
    lanes = [lane["lane"] for lane in board["lanes"]]
    assert {"analysis", "manager", "owner", "coding", "testing", "devops"} <= set(lanes)


@verifies("COM-516", note="#AC-10 — with element_id one call returns only rows")
def test_delivery_board_narrows_to_element_subtree(
    tmp_path: Path, bound_project, monkeypatch
):
    """
    of that element and its model-tree descendants; without it, every element
    in flight in the window."""
    from src.agents.questions import QuestionList

    storage = _make_storage(tmp_path)
    _board_element(storage, "IMP-ROOT", ElementStatus.DRAFT, children=["IMP-CHILD"])
    _board_element(
        storage,
        "IMP-CHILD",
        ElementStatus.BLOCKED,
        parent="IMP-ROOT",
        children=["IMP-LEAF"],
    )
    _board_element(storage, "IMP-LEAF", ElementStatus.REVIEWED, parent="IMP-CHILD")
    _board_element(storage, "IMP-OTHER", ElementStatus.DRAFT)
    QuestionList(tmp_path).ask(
        "operator", "Leaf scope?", ["yes", "no"], source="IMP-LEAF", audience="team"
    )
    QuestionList(tmp_path).ask(
        "operator", "Other scope?", ["yes", "no"], source="IMP-OTHER", audience="team"
    )
    _set_delivery_plugin(monkeypatch, loaded=False)
    handler = MCPHandler(project_path=tmp_path, writable=False)

    narrowed = _board_rows(
        _call(handler, "delivery_board", {"window": "24h", "element_id": "IMP-ROOT"})
    )
    assert set(narrowed) == {"IMP-ROOT", "IMP-CHILD", "IMP-LEAF"}
    assert narrowed["IMP-LEAF"] == "owner"

    everything = _board_rows(_call(handler, "delivery_board", {"window": "24h"}))
    assert set(everything) == {"IMP-ROOT", "IMP-CHILD", "IMP-LEAF", "IMP-OTHER"}


@verifies("COM-1845", note="with element_id fix_rounds_per_plan holds only the")
def test_delivery_board_fix_rounds_narrow(tmp_path: Path, bound_project, monkeypatch):
    """
    plans of the returned rows; the share and its counts stay project-wide;
    without element_id every plan is listed."""
    from datetime import UTC, datetime

    from src.mcp import journal_tools

    storage = _make_storage(tmp_path)
    for n in (1, 2, 3):
        _board_element(storage, f"IMP-{n}", ElementStatus.DRAFT)
    _set_delivery_plugin(monkeypatch, loaded=False)
    now = datetime.now(UTC).isoformat()
    state = {
        "elements": {
            f"IMP-{n}": {
                "kind": "requirement",
                "plan_id": f"P-{n}",
                "last_event_ts": now,
            }
            for n in (1, 2, 3)
        },
        "plans": {f"P-{n}": {"status": "running"} for n in (1, 2, 3)},
    }
    monkeypatch.setattr(
        journal_tools, "projection_get", lambda *_a, **_k: {"state": state}
    )
    monkeypatch.setattr(journal_tools, "_plan_last_work_ts", lambda *_a: now)
    share = {
        "share": 0.5,
        "failed": 1,
        "total": 2,
        "fix_rounds_per_plan": {"P-1": 2, "P-2": 1, "P-3": 4},
    }
    monkeypatch.setattr(
        journal_tools, "_deterministic_failure_share", lambda _p: dict(share)
    )

    def board(**kw):
        return journal_tools.delivery_board(
            tmp_path, window="24h", storage=storage, **kw
        )

    narrowed = board(element_id="IMP-2")["deterministic_failure_share"]
    full = board()["deterministic_failure_share"]
    assert narrowed["fix_rounds_per_plan"] == {"P-2": 1}
    assert full["fix_rounds_per_plan"] == share["fix_rounds_per_plan"]
    rest = lambda d: {k: v for k, v in d.items() if k != "fix_rounds_per_plan"}  # noqa: E731
    assert rest(narrowed) == rest(full) == rest(share)


# ======================================================================
# COM-915 — load-time tools fold the journal incrementally by seq
# ======================================================================

_PROFILE_DECISION = "llm/profile-decision"


def _append_profile_decisions(
    project: Path, start: int, count: int, decision: str | None = None
) -> None:
    writer = JournalWriter(project)
    for i in range(start, start + count):
        writer.append(
            _PROFILE_DECISION,
            {
                "profile": "reasoning",
                "route_index": i % 3,
                "provider": "p",
                "model": "m",
                "decision": decision or ("used" if i % 2 else "resumed"),
            },
        )


def _spy_journal_reads(monkeypatch) -> list[int]:
    """Seqs of every journal event read from now on, by any reader."""
    from src.journal.reader import JournalReader

    seqs: list[int] = []
    orig = JournalReader.iter_events

    def spy(self, **kw):
        for ev in orig(self, **kw):
            seqs.append(ev.seq)
            yield ev

    monkeypatch.setattr(JournalReader, "iter_events", spy)
    return seqs


@verifies("COM-915", note="#AC-1 — agent_health, inbox, summarize_runtime and")
def test_load_time_tools_fold_journal_incrementally(tmp_path: Path, monkeypatch):
    """
    registry_get read no journal events on a repeat call without new events,
    only the new tail after appends, and match a full rebuild."""
    from src import tracing
    from src.journal import seq_cache
    from src.journal.projections import restore_to_journal_head
    from src.journal.reader import JournalReader
    from src.mcp import journal_tools, registry_tools, runtime_tools
    from tests.test_mcp_registry_tools import (
        _install_example_agents_yaml,
    )

    seq_cache.invalidate()
    registry_tools._PROFILE_FOLDS.clear()
    _make_storage(tmp_path)
    _install_example_agents_yaml(tmp_path)

    def call_all() -> dict:
        return {
            "agent_health": registry_tools.agent_health(tmp_path)["agents"],
            "inbox": journal_tools.inbox(tmp_path),
            "summarize_runtime": runtime_tools.summarize_runtime(tmp_path),
            "registry_get": registry_tools.registry_get(tmp_path),
        }

    def full_rebuild() -> dict:
        seq_cache.invalidate()
        registry_tools._PROFILE_FOLDS.clear()
        return registry_tools._fold_profile_decisions(tmp_path)

    try:
        _append_profile_decisions(tmp_path, 0, 20)
        restore_to_journal_head(tmp_path)  # the writer's save (COM-2690)
        # summarize_runtime counts op events, these calls' own included: record
        # none, so a repeat call has nothing new to answer.
        tracing.drain_op_events()
        monkeypatch.setattr(tracing, "emit_op_event", lambda *a, **k: None)
        first = call_all()

        # Repeat call without new events: no journal event is read.
        reads = _spy_journal_reads(monkeypatch)
        assert call_all() == first
        assert reads == []

        # After appends: each fold (agent_stats projection, profile
        # decisions) reads only the new tail, never from the start.
        last_seq = JournalReader(tmp_path).last_seq()
        _append_profile_decisions(tmp_path, 20, 3, "suspended")
        call_all()
        tail = [last_seq + 1, last_seq + 2, last_seq + 3]
        assert reads and all(seq in tail for seq in reads), reads
        assert set(reads) == set(tail)

        # The incrementally folded state matches a full rebuild.
        incremental = registry_tools._fold_profile_decisions(tmp_path)
        incremental = (dict(incremental[0]), dict(incremental[1]))
        rebuilt = full_rebuild()
        assert (dict(rebuilt[0]), dict(rebuilt[1])) == incremental
    finally:
        seq_cache.invalidate()
        registry_tools._PROFILE_FOLDS.clear()


@verifies(
    "REQ-099",
    note="a since_ts+limit read uses journal_events_ts and parses limit+1 rows.",
)
def test_journal_query_since_ts_limit_reads_only_returned_rows(
    tmp_path: Path, monkeypatch
):
    """"""
    import sqlite3

    from src.journal import store
    from src.journal.models import JournalEvent
    from src.mcp.journal_tools import journal_query

    conn = store.connect(tmp_path)
    assert conn is not None
    rows = [
        (
            i,
            f"2026-10-06T{i // 3600:02d}:{i // 60 % 60:02d}:{i % 60:02d}+00:00",
            json.dumps(
                {
                    "seq": i,
                    "ts": f"2026-10-06T{i // 3600:02d}:{i // 60 % 60:02d}:{i % 60:02d}+00:00",
                    "kind": "run/step",
                    "run_id": "r1",
                    "agent": "a",
                    "elements": [],
                    "payload": {},
                }
            ),
        )
        for i in range(1, 3001)
    ]
    conn.executemany(
        "INSERT INTO journal_events (seq, ts, data) VALUES (?, ?, ?)", rows
    )
    conn.close()

    parsed = []
    real = JournalEvent.model_construct
    monkeypatch.setattr(
        JournalEvent,
        "model_construct",
        classmethod(lambda cls, **data: parsed.append(1) or real(**data)),
    )
    since = "2026-10-06T00:00:00+00:00"
    asc = journal_query(tmp_path, since_ts=since, limit=10, order="asc")
    assert [e["seq"] for e in asc["events"]] == list(range(1, 11))
    assert asc["truncated"] is True
    assert len(parsed) == 11
    parsed.clear()
    desc = journal_query(tmp_path, since_ts=since, limit=10)
    assert [e["seq"] for e in desc["events"]] == list(range(3000, 2990, -1))
    assert len(parsed) == 11

    conn = sqlite3.connect(store.db_path(tmp_path))
    plan = conn.execute(
        "EXPLAIN QUERY PLAN SELECT data FROM journal_events WHERE ts >= ? ORDER BY ts, seq LIMIT 5",
        (since,),
    ).fetchall()
    conn.close()
    assert any("journal_events_ts" in str(r) for r in plan)


def _host_with_attrs(storage: FilesystemStorage, host_id: str, attrs: dict) -> None:
    storage.write_element(
        Element(
            id=host_id,
            aspect="implementation",
            element_type="host",
            title=host_id,
            status=ElementStatus.CONFIRMED,
            attributes=attrs,
        )
    )


@verifies("CON-073", note="the host row is the host element's deploy_failed")
def test_deploy_failed_hosts_reads_host_element_count(tmp_path: Path):
    """
    mark and deploy_failed_count, not a count of deploy/failed events."""
    from src.mcp.journal_tools import _deploy_failed_hosts

    storage = _make_storage(tmp_path)
    _host_with_attrs(
        storage, "HOST-A", {"deploy_failed": True, "deploy_failed_count": 3}
    )
    _host_with_attrs(storage, "HOST-B", {"commit": "abc"})
    JournalWriter(tmp_path).append("deploy/failed", payload={"host": "HOST-B"})

    assert _deploy_failed_hosts(storage) == [
        {"host": "HOST-A", "consecutive_failed_deploys": 3}
    ]
    assert _deploy_failed_hosts(None) == []


@verifies("CON-073", note="the banner is the newest open incident, never one")
def test_deploy_failing_returns_newest_open_incident(tmp_path: Path):
    """
    with a resolved event."""
    from src.mcp.journal_tools import _deploy_failing

    writer = JournalWriter(tmp_path)
    opened = "delivery/deploy-incident-opened"
    writer.append(opened, payload={"incident_id": "I1", "error": "old"})
    writer.append(opened, payload={"incident_id": "I2", "error": "mid"})
    writer.append(
        "delivery/deploy-incident-repeat", payload={"incident_id": "I1", "error": "old"}
    )
    assert _deploy_failing(tmp_path)["signature"] == "old"
    writer.append("delivery/deploy-incident-resolved", payload={"incident_id": "I1"})
    writer.append(
        "delivery/deploy-incident-repeat", payload={"incident_id": "I1", "error": "old"}
    )
    assert _deploy_failing(tmp_path)["signature"] == "mid"
    writer.append("delivery/deploy-incident-resolved", payload={"incident_id": "I2"})
    assert _deploy_failing(tmp_path) is None


@verifies("MOD-001", note="superseded and terminal plans leave the manager")
def test_delivery_board_manager_lane_live_only(tmp_path: Path, monkeypatch):
    """
    lane for the closed lane; lane counts equal their rows."""
    from src.mcp import journal_tools

    state = {
        "elements": {
            e: {
                "kind": "requirement",
                "plan_id": p,
                "last_event_ts": "2999-01-01T00:00:00+00:00",
            }
            for e, p in (("A", "P1"), ("B", "P2"), ("C", "P3"))
        },
        "plans": {
            "P1": {"status": "in_progress"},
            "P2": {"status": "superseded", "superseded_by": "P1"},
            "P3": {"status": "in_progress", "terminal": True},
        },
    }
    monkeypatch.setattr(
        journal_tools, "projection_get", lambda *a, **k: {"state": state}
    )
    board = journal_tools.delivery_board(tmp_path, window="24h")
    lanes = {lane["lane"]: lane for lane in board["lanes"]}
    assert [r["element"] for r in lanes["manager"]["rows"]] == ["A"]
    assert sorted(r["element"] for r in lanes["closed_unconfirmed"]["rows"]) == [
        "B",
        "C",
    ]
    assert all(lane["count"] == len(lane["rows"]) for lane in board["lanes"])


@verifies("COM-2127", note="read_card_slice takes the element's slice by key.")
def test_load_card_reads_indexed_slice(tmp_path: Path, monkeypatch) -> None:
    """"""
    from src.mcp import journal_tools

    states = {
        "delivery_state": {
            "elements": {"E-1": {"plan_id": "P"}, "E-2": {"plan_id": "Q"}},
            "plans": {"P": {"status": "x"}, "Q": {"status": "y"}},
        },
        "element_versions": {"elements": {"E-1": {"versions": [{"ts": "t"}]}}},
        "card_details": {"plans": {"P": {"1": {"goal": "g"}}}, "attempt_ts": {}},
        "task_records": {
            "plan_index": {"P": ["P::1"], "Q": ["Q::1"]},
            "task_last_ts": {"P::1": "2030-01-01", "Q::1": "2030-01-01"},
            "task_records": {
                "P::1": {"attempts": {"1": {"attempt": 1, "cost_usd": 2.0}}},
            },
        },
    }
    monkeypatch.setattr(
        journal_tools,
        "projection_get",
        lambda _p, key, **_kwargs: {"key": key, "state": states[key]},
    )
    monkeypatch.setattr(
        journal_tools, "get_merged_projections", lambda: dict.fromkeys(states)
    )
    # Plan Q's task is absent from task_records: touching it would KeyError.
    got = journal_tools.read_card_slice(tmp_path, element_id="E-1", since="")
    assert got["plan_id"] == "P"
    assert got["versions"] == [{"ts": "t"}]
    assert set(got["latest"]) == {"1"}


@verifies("COM-2127", note="rows commit with the event; the slice is read by key.")
def test_projection_tables_in_write_transaction(tmp_path: Path, monkeypatch) -> None:
    """"""
    from src.journal import store
    from src.journal.models import JournalEvent
    from src.journal.projections import card_rows
    from src.journal.projections.element_versions import ElementVersionsProjection
    from src.mcp import journal_tools

    monkeypatch.setattr(
        ElementVersionsProjection, "count_owner_versions", lambda *a: None
    )

    def event(kind: str, elements: list[str], **payload) -> JournalEvent:
        return JournalEvent(
            seq=1,
            ts="2030-01-01T00:00:00Z",
            kind=kind,
            elements=elements,
            payload={"project": tmp_path.name, "copy": "blue", **payload},
        )

    store.append_event(
        tmp_path,
        event(
            "element/changed",
            ["E-1"],
            element_id="E-1",
            action="update",
            before_hash="a",
            after_hash="b",
        ),
    )
    store.append_event(
        tmp_path,
        event("plan/applied", [], plan_id="P", tasks=[{"id": "P::1", "goal": "do it"}]),
    )
    conn = store.connect(tmp_path, create=False)
    try:
        assert (
            card_rows.applied_seq(conn)
            == conn.execute("SELECT MAX(seq) FROM journal_events").fetchone()[0]
            == 2
        )
        indexes = {r[1] for r in conn.execute("PRAGMA index_list(card_task_rows)")}
        assert "card_task_rows_plan" in indexes
        # A failing projection write rolls back with the event: nothing half-stored.
        monkeypatch.setattr(
            card_rows, "apply_event", lambda *a: (_ for _ in ()).throw(ValueError)
        )
    finally:
        conn.close()
    store.append_event(tmp_path, event("element/changed", ["E-1"], element_id="E-1"))
    conn = store.connect(tmp_path, create=False)
    try:
        assert card_rows.applied_seq(conn) == 2  # lagging: readers fall back
    finally:
        conn.close()
    monkeypatch.undo()

    def no_json(*_a, **_k):
        raise AssertionError("a projection JSON state was read")

    monkeypatch.setattr(journal_tools, "projection_get", no_json)
    monkeypatch.setattr(journal_tools, "get_merged_projections", lambda: {})
    # Rows are behind the head (seq 3), so catch the table up as a restart would.
    conn = store.connect(tmp_path)
    try:
        assert card_rows.read_slice(conn, "E-1", "P")["facts"] == {
            "P::1": {"goal": "do it", "fix_rounds": 0}
        }
        versions = card_rows.read_slice(conn, "E-1", "P")["versions"]
        assert [v["after_hash"] for v in versions][0] == "b"
    finally:
        conn.close()


def _bulk_store(tmp_path: Path, count: int = 4000) -> FilesystemStorage:
    """A store with ``count`` cached elements; the extra ones are summaries
    only, so the test stays fast while every list call sees the full size."""
    from src.storage.models import element_to_summary

    storage = _make_storage(tmp_path)
    _host_with_attrs(
        storage, "HOST-A", {"deploy_failed": True, "deploy_failed_count": 2}
    )
    for n in range(count):
        element = Element(
            id=f"IMP-{n}",
            aspect="implementation",
            element_type="module",
            title=f"m{n}",
            status=ElementStatus.CONFIRMED,
        )
        storage._summary_cache[element.id] = element_to_summary(element)
        storage._aspect_index.setdefault("implementation", set()).add(element.id)
    return storage


@verifies("COM-2127", note="the card header reads by key: no listing of all")
def test_load_card_header_no_scan_under_writes(tmp_path: Path, monkeypatch) -> None:
    """
    elements, within 50 ms, with writes between calls."""
    import time

    from src.mcp import journal_tools

    storage = _bulk_store(tmp_path)
    assert len(storage._summary_cache) >= 4000

    def no_scan(*_a, **_k):
        raise AssertionError("listed all elements")

    monkeypatch.setattr(storage, "list_all", no_scan)
    element = storage.read_element("HOST-A")
    elapsed = []
    for n in range(3):
        _host_with_attrs(storage, f"HOST-W{n}", {"commit": str(n)})  # a write
        monkeypatch.setattr(storage, "list_all", no_scan)
        start = time.perf_counter()
        header = journal_tools._card_header_fields(
            tmp_path, storage, element, versions=[]
        )
        elapsed.append(time.perf_counter() - start)
        assert header["aspect"] == "implementation"
    assert min(elapsed) < 0.05, elapsed


@verifies("COM-2127", note="failed hosts and open questions come from")
def test_delivery_board_indexed_under_writes(tmp_path: Path, monkeypatch) -> None:
    """
    indexes: no aspect walk, within 300 ms, with writes between calls."""
    import time

    from src.agents.questions import QuestionList
    from src.mcp import journal_tools

    storage = _bulk_store(tmp_path)
    QuestionList(tmp_path).ask(
        "analyst", "Pick one?", ["a", "b"], source="HOST-A", audience="owner"
    )

    def no_walk(*_a, **_k):
        raise AssertionError("walked the aspect list")

    monkeypatch.setattr(storage, "list_aspect", no_walk)
    monkeypatch.setattr(storage, "list_all", no_walk)
    monkeypatch.setattr(
        journal_tools,
        "projection_get",
        lambda *a, **k: {
            "state": {"elements": {"HOST-A": {"kind": "requirement"}}, "plans": {}}
        },
    )
    elapsed = []
    for n in range(3):
        _host_with_attrs(storage, f"HOST-W{n}", {"commit": str(n)})  # a write
        JournalWriter(tmp_path).append("deploy/failed", payload={"host": "HOST-A"})
        monkeypatch.setattr(storage, "list_aspect", no_walk)
        monkeypatch.setattr(storage, "list_all", no_walk)
        start = time.perf_counter()
        board = journal_tools.delivery_board(tmp_path, window="24h", storage=storage)
        elapsed.append(time.perf_counter() - start)
        assert board["deploy_failed_hosts"] == [
            {"host": "HOST-A", "consecutive_failed_deploys": 2}
        ]
        owner = next(l for l in board["lanes"] if l["lane"] == "owner")
        assert owner["rows"][0]["where_now"]["state"] == "question"
    assert min(elapsed) < 0.3, elapsed


@verifies("COM-609", "COM-2127")
def _production_size_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A journal whose ``card_task_rows`` hold over 50 MB (E3), plus the rows
    of one element ``E-1`` in plan ``P`` written by real events."""
    from src.journal import store
    from src.journal.models import JournalEvent
    from src.journal.projections.element_versions import ElementVersionsProjection

    monkeypatch.setattr(
        ElementVersionsProjection, "count_owner_versions", lambda *a: None
    )
    store.append_event(
        tmp_path,
        JournalEvent(
            seq=1,
            ts="2030-01-01T00:00:00Z",
            kind="plan/applied",
            elements=[],
            payload={
                "project": tmp_path.name,
                "copy": "blue",
                "plan_id": "P",
                "tasks": [{"id": "P::1", "goal": "do it"}],
            },
        ),
    )
    conn = store.connect(tmp_path)
    try:
        blob = json.dumps({"attempt": 1, "pad": "x" * 55_000})
        conn.executemany(
            "INSERT INTO card_task_rows VALUES (?, '1', ?, '2030-01-01', '2030-01-01', ?)",
            [(f"F{n}::1", f"F{n}", blob) for n in range(1000)],
        )
        conn.commit()
        (size,) = conn.execute(
            "SELECT SUM(LENGTH(data)) FROM card_task_rows"
        ).fetchone()
    finally:
        conn.close()
    assert size > 50_000_000


def _only_delivery_state(monkeypatch, state: dict) -> None:
    from src.mcp import journal_tools

    def projection_get(_p, key, **_kwargs):
        if key != "delivery_state":
            raise AssertionError(f"a whole projection state was read: {key}")
        return {"key": key, "state": state}

    monkeypatch.setattr(journal_tools, "projection_get", projection_get)
    monkeypatch.setattr(
        journal_tools, "get_merged_projections", lambda: {"delivery_state": {}}
    )


@verifies("COM-2127", note="with task_records over 50 MB and writes between")
def test_load_card_production_size_projections(tmp_path: Path, monkeypatch) -> None:
    """
    calls, the card slice reads the element's rows by key within 50 ms."""
    import time

    from src.journal import store
    from src.journal.models import JournalEvent
    from src.mcp import journal_tools

    _production_size_store(tmp_path, monkeypatch)
    _only_delivery_state(
        monkeypatch,
        {"elements": {"E-1": {"plan_id": "P"}}, "plans": {"P": {"status": "x"}}},
    )
    elapsed = []
    for n in range(3):
        store.append_event(
            tmp_path,
            JournalEvent(
                seq=1,
                ts="2030-01-01T00:00:00Z",
                kind="element/changed",
                elements=["E-1"],
                payload={
                    "project": tmp_path.name,
                    "copy": "blue",
                    "element_id": "E-1",
                    "action": "update",
                    "before_hash": "a",
                    "after_hash": f"h{n}",
                },
            ),
        )  # a write
        start = time.perf_counter()
        got = journal_tools.read_card_slice(tmp_path, element_id="E-1", since="")
        elapsed.append(time.perf_counter() - start)
        assert got["plan_id"] == "P"
        assert got["facts"]["P::1"]["goal"] == "do it"
        assert len(got["versions"]) == n + 1
    assert min(elapsed) < 0.05, elapsed


@verifies("COM-2127", note="with task_records over 50 MB and writes between")
def test_delivery_board_production_size_projections(
    tmp_path: Path, monkeypatch
) -> None:
    """
    calls, the board answers within 300 ms with the plan activity folded once per call."""
    import time

    from src.mcp import journal_tools

    storage = _bulk_store(tmp_path)
    _production_size_store(tmp_path, monkeypatch)
    _only_delivery_state(
        monkeypatch,
        {
            "elements": {
                f"R-{n}": {"kind": "requirement", "plan_id": "P"} for n in range(30)
            },
            "plans": {"P": {"status": "x"}},
        },
    )
    connects: list[int] = []
    original = journal_tools._plan_activity
    monkeypatch.setattr(
        journal_tools,
        "_plan_activity",
        lambda *a, **k: connects.append(1) or original(*a, **k),
    )
    monkeypatch.setattr(
        storage, "list_aspect", lambda *a, **k: (_ for _ in ()).throw(AssertionError)
    )
    elapsed = []
    for n in range(3):
        _host_with_attrs(storage, f"HOST-W{n}", {"commit": str(n)})  # a write
        JournalWriter(tmp_path).append("deploy/failed", payload={"host": "HOST-A"})
        connects.clear()
        start = time.perf_counter()
        board = journal_tools.delivery_board(tmp_path, window="24h", storage=storage)
        elapsed.append(time.perf_counter() - start)
        assert board["deploy_failed_hosts"] == [
            {"host": "HOST-A", "consecutive_failed_deploys": 2}
        ]
        assert len(connects) <= 1, connects
    assert min(elapsed) < 0.3, elapsed


@verifies("COM-516", note="every delivery_board row carries the element title.")
def test_delivery_board_row_title_is_element_title(
    tmp_path: Path, bound_project, monkeypatch
):
    """"""
    storage = _make_storage(tmp_path)
    storage.write_element(
        Element(
            id="IMP-TITLED",
            aspect="sources",
            element_type="source",
            title="Titled source",
            status=ElementStatus.DRAFT,
        )
    )
    handler = MCPHandler(project_path=tmp_path, writable=False)
    _set_delivery_plugin(monkeypatch, loaded=False)
    board = _call(handler, "delivery_board", {"window": "24h"})
    titles = {
        row["element"]: row.get("title")
        for lane in board["lanes"]
        for row in lane["rows"]
    }
    assert titles["IMP-TITLED"] == "Titled source"


@verifies("COM-516", note="each delivery_board row carries the element title.")
def test_delivery_board_row_title(tmp_path: Path, bound_project, monkeypatch):
    """"""
    storage = _make_storage(tmp_path)
    _board_element(storage, "IMP-TITLED", ElementStatus.DRAFT)
    handler = MCPHandler(project_path=tmp_path, writable=False)
    _set_delivery_plugin(monkeypatch, loaded=False)
    board = _call(handler, "delivery_board", {"window": "24h"})
    rows = {r["element"]: r for lane in board["lanes"] for r in lane["rows"]}
    assert rows["IMP-TITLED"]["title"] == "IMP-TITLED"


# ======================================================================
# COM-516 AC-13 / AC-14: view-data answers from projections within budget
# ======================================================================


@verifies("COM-516")
class TestViewDataFromProjections:
    """"""

    def _env(self, tmp_path: Path) -> MCPHandler:
        storage = _make_storage(tmp_path)
        storage.write_element(
            Element(
                id="HOST-001",
                aspect="implementation",
                element_type="host",
                title="Production",
                status=ElementStatus.CONFIRMED,
            )
        )
        return MCPHandler(project_path=tmp_path, writable=False)

    @verifies("COM-516", note="#AC-13")
    def test_element_view_run_time_summary_over_1000_events(
        self, tmp_path: Path
    ) -> None:
        """"""
        import time

        handler = self._env(tmp_path)
        writer = JournalWriter(tmp_path)
        for i in range(1100):
            writer.append(
                "tool/call" if i % 2 else "run/started",
                {"blob": "x" * 500},
                run_id="R1",
                agent="coding",
                elements=["HOST-001"],
            )
        args = {
            "project_path": str(tmp_path),
            "element_id": "HOST-001",
            "time": "run-time",
            "media": "text",
            "window": "7d",
        }
        _call(handler, "element_view", args)  # warm the element index
        started = time.perf_counter()
        data = _call(handler, "element_view", args)
        elapsed = time.perf_counter() - started
        assert data["available"] is True
        assert data["kind_counts"]["tool/call"] == 550
        assert sum(b["count"] for b in data["hour_bins"]) == data["event_count"]
        assert 0 < len(data["last_events"]) <= 50
        assert all("payload" not in e for e in data["last_events"])
        assert len(json.dumps(data)) <= 64 * 1024
        assert elapsed < 0.2, f"element_view took {elapsed:.3f}s"

        empty = _call(handler, "element_view", {**args, "media": "image"})
        assert empty["available"] is False
        assert empty["reason"]
        assert {"time": "run-time", "media": "text"} in empty["available_combinations"]

        # element_events: pages of at most 200, the cursor gives the next page
        ev = {k: args[k] for k in ("project_path", "element_id", "window")}
        first = _call(handler, "element_events", {**ev, "cursor": 0, "limit": 1000})
        assert first["count"] <= 200
        assert first["next_cursor"] is not None
        second = _call(
            handler,
            "element_events",
            {**ev, "cursor": first["next_cursor"], "limit": 1000},
        )
        assert second["count"] > 0

    @verifies("COM-516", note="#AC-14")
    def test_view_data_budget_with_pipeline_running(self, tmp_path: Path) -> None:
        """"""
        import time

        from src.agents.questions import QuestionList

        handler = self._env(tmp_path)
        writer = JournalWriter(tmp_path)
        for _ in range(300):
            writer.append("tool/call", {"a": 1}, run_id="R1", elements=["HOST-001"])
        QuestionList(tmp_path).ask(
            "operator",
            "Which stand?",
            ["yes", "no"],
            source="HOST-001",
            audience="team",
        )
        p = str(tmp_path)
        calls = {
            "tree": {"project_path": p},
            "runtime_summary": {
                "project_path": p,
                "element_id": "HOST-001",
                "window": "7d",
            },
            "inbox": {"project_path": p, "for_role": "operator"},
            "delivery_board": {"project_path": p, "window": "24h"},
        }
        results = {}
        for name, args in calls.items():
            _call(handler, name, args)  # warm
        # the pipeline is simulated as running: an engine sweep holds its lock
        from src.mcp import journal_tools

        with patch.object(journal_tools, "_pipeline_running", True, create=True):
            for name, args in calls.items():
                started = time.perf_counter()
                results[name] = _call(handler, name, args)
                elapsed = time.perf_counter() - started
                assert elapsed < 0.2, f"{name} took {elapsed:.3f}s"
        impl = {a["aspect"]: a for a in results["tree"]["aspects"]}["implementation"]
        assert impl["count"] >= 1

        def _walk(nodes):
            for n in nodes:
                yield n
                yield from _walk(n.get("children", []))

        assert all("count" in n for n in _walk(impl["nodes"]))
        assert "open_count" in results["inbox"]


@verifies("COM-516", note="#AC-16 — delivery_board and inbox answer under 200 ms")
def test_view_data_not_blocked_by_code_snapshot(
    tmp_path: Path, tmp_path_factory, monkeypatch
) -> None:
    """
    while a code snapshot of over 20,000 files runs."""
    import os
    import subprocess
    import threading
    import time

    from src.agents.questions import QuestionList

    storage = _make_storage(tmp_path)
    _board_element(storage, "IMP-DRAFT", ElementStatus.DRAFT)
    QuestionList(tmp_path).ask(
        "operator",
        "Which stand?",
        ["yes", "no"],
        source="IMP-DRAFT",
        audience="owner",
        category="product",
    )
    _set_delivery_plugin(monkeypatch, loaded=False)
    handler = MCPHandler(project_path=tmp_path, writable=False)
    p = str(tmp_path)
    calls = {
        "delivery_board": {"project_path": p, "window": "24h"},
        "inbox": {"project_path": p, "for_role": "operator"},
    }
    for name, args in calls.items():
        _call(handler, name, args)  # warm

    # A dirty work tree of 20,200 files, snapshotted the way a run boundary
    # does it: stage everything into a throwaway index and write the tree.
    repo = tmp_path_factory.mktemp("code")
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    for d in range(101):
        folder = repo / f"pkg{d:03d}"
        folder.mkdir()
        for f in range(200):
            (folder / f"m{f:03d}.py").write_text(f"X = {d * 200 + f}\n")
    index = repo / ".git" / "snapshot-index"
    env = {**os.environ, "GIT_INDEX_FILE": str(index)}
    git = ["git", "-C", str(repo)]
    stop = threading.Event()
    started = threading.Event()
    snapshots: list[tuple[float, float, str]] = []
    errors: list[BaseException] = []

    def _snapshot_loop() -> None:
        try:
            while not stop.is_set():
                index.unlink(missing_ok=True)
                begin = time.perf_counter()
                started.set()
                subprocess.run([*git, "add", "-A"], env=env, check=True)
                tree = subprocess.run(
                    [*git, "write-tree"],
                    env=env,
                    check=True,
                    capture_output=True,
                    text=True,
                ).stdout.strip()
                snapshots.append((begin, time.perf_counter(), tree))
        except BaseException as exc:  # noqa: BLE001 - reported by the test
            errors.append(exc)
            started.set()

    worker = threading.Thread(target=_snapshot_loop, daemon=True)
    worker.start()
    timings: list[tuple[str, float, float]] = []
    try:
        assert started.wait(30)
        time.sleep(0.05)  # git is hashing the work tree
        for _ in range(3):
            for name, args in calls.items():
                begin = time.perf_counter()
                result = _call(handler, name, args)
                timings.append((name, begin, time.perf_counter()))
                if name == "inbox":
                    assert result["open_count"] >= 1
                else:
                    assert result["lanes"]
    finally:
        stop.set()
        worker.join(120)
    assert not errors, errors
    assert snapshots, "no code snapshot completed"
    listed = subprocess.run(
        [*git, "ls-tree", "-r", "--name-only", snapshots[0][2]],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.splitlines()
    assert len(listed) > 20_000
    for name, begin, end in timings:
        assert any(s < end and begin < e for s, e, _ in snapshots), (
            f"{name} did not overlap a running snapshot"
        )
        assert end - begin < 0.2, f"{name} took {end - begin:.3f}s"


@verifies("COM-1012", note="inbox reads while another holder has the store lock.")
def test_inbox_dirty_read_no_store_lock(tmp_path: Path) -> None:
    """"""
    import fcntl
    import time

    from src.agents.questions import QuestionList
    from src.mcp.journal_tools import inbox

    ql = QuestionList(tmp_path)
    ql.ask("analyst", "Which plan?", ["a", "b"], audience="owner")
    ql.ask("coding", "Which format?", ["y", "n"], audience="team")
    row = ql._store.list_all()[0]
    with open(tmp_path / "questions.jsonl.lock", "a+") as held:
        fcntl.flock(held.fileno(), fcntl.LOCK_EX)
        try:
            # Change the file so the read cache is stale, then read under the lock.
            with open(tmp_path / "questions.jsonl", "a", encoding="utf-8") as f:
                f.write(json.dumps({**row, "id": "Q-9999", "audience": "team"}) + "\n")
            start = time.monotonic()
            data = inbox(tmp_path)
            assert time.monotonic() - start < 2
        finally:
            fcntl.flock(held.fileno(), fcntl.LOCK_UN)
    assert (data["open_count_owner"], data["open_count_team"]) == (1, 2)
    assert data["open_count"] == data["open_count_owner"]  # SRC-779
    assert all(q["audience"] in ("owner", "team") for q in data["questions"])


@verifies("REQ-392", note="limit 1 returns one record, not a page, from both reads.")
def test_journal_query_limit_bounds_answer(tmp_path: Path):
    """"""
    from src.journal.store import append_op_event
    from src.mcp.journal_tools import journal_query
    from src.mcp.runtime_tools import query_runtime

    writer = JournalWriter(tmp_path)
    for i in range(5):
        writer.append("deploy/failed", payload={"host": f"HOST-{i}"})
        append_op_event(
            tmp_path,
            {
                "ts": f"2026-01-01T00:00:{i:02d}+00:00",
                "element_id": "MOD-001",
                "operation": "write",
                "event": "write/done",
                "level": "info",
                "message": "m",
                "run_id": "run-1",
                "outcome": "ok",
            },
        )

    for order in ("asc", "desc"):
        journal = journal_query(tmp_path, limit=1, order=order)
        assert journal["count"] == 1 and len(journal["events"]) == 1
        assert journal["truncated"] is True
    full = journal_query(tmp_path, limit=5)
    assert full["count"] == 5 and full["truncated"] is False
    assert len(json.dumps(journal_query(tmp_path, limit=1))) < len(json.dumps(full)) / 2

    runtime = query_runtime(tmp_path, limit=1)
    assert runtime["count"] == 1 and len(runtime["events"]) == 1
    assert runtime["next_cursor"] == runtime["events"][0]["seq"]
    assert (
        len(json.dumps(runtime)) < len(json.dumps(query_runtime(tmp_path, limit=5))) / 2
    )


@pytest.mark.parametrize("indexed", [False, True])
@verifies("REQ-399", note="cold card reads finish under a 10 s writer lock.")
def test_load_card_no_writer_lock_wait(tmp_path: Path, monkeypatch, indexed):
    """"""
    import copy
    import sqlite3
    import threading
    import time
    from concurrent.futures import ThreadPoolExecutor
    from datetime import UTC, datetime
    from types import SimpleNamespace

    from src.journal import projections, store
    from src.journal.models import JournalEvent
    from src.journal.projections import cache, card_rows
    from src.mcp import journal_tools

    storage = _make_storage(tmp_path)
    storage.write_element(
        Element(
            id="HOST-001",
            aspect="implementation",
            element_type="host",
            title="Committed card",
            content="The element's own text.",
        )
    )
    now = datetime.now(UTC).isoformat()
    registered = dict(projections.PROJECTIONS)
    registered["delivery_state"] = SimpleNamespace(
        key="delivery_state",
        initial=lambda: {"version": 1, "elements": {}, "plans": {}, "last_seq": 0},
    )
    monkeypatch.setattr(projections, "get_merged_projections", lambda: registered)
    monkeypatch.setattr(journal_tools, "get_merged_projections", lambda: registered)
    states = {key: projection.initial() for key, projection in registered.items()}
    states["delivery_state"].update(
        elements={"HOST-001": {"plan_id": "P"}},
        plans={"P": {"wbs": {"T1": []}, "task_status": {"T1": "done"}}},
    )
    record = {"attempt": 1, "role": "coding", "cost_usd": 0.25, "tokens": 100}
    states["task_records"].update(
        task_records={"P::T1": {"attempts": {"1": record}}},
        plan_index={"P": ["P::T1"]},
        task_last_ts={"P::T1": now},
        seq=1,
    )
    states["card_details"]["attempt_ts"] = {"P::T1": {"1": now}}
    for key in ("delivery_state", "task_records", "card_details", "element_versions"):
        states[key]["last_seq"] = 1
        cache.ProjectionCache(tmp_path)._save(registered[key], states[key], 1)

    conn = store.connect(tmp_path)
    event = JournalEvent(seq=1, ts=now, kind="deploy/done", payload={})
    conn.execute(
        "INSERT OR REPLACE INTO journal_events VALUES (1, ?, ?)",
        (now, event.model_dump_json()),
    )
    conn.execute(
        "INSERT OR REPLACE INTO journal_meta VALUES (?, ?)",
        (card_rows.SEQ_KEY, "1" if indexed else "0"),
    )
    conn.execute(
        "INSERT INTO card_task_rows VALUES (?, ?, ?, ?, ?, ?)",
        ("P::T1", "1", "P", now, now, json.dumps(record)),
    )
    conn.close()

    dirty = copy.deepcopy(states["task_records"])
    dirty["task_records"]["P::T1"]["attempts"]["1"]["cost_usd"] = 999
    live_key = (str(tmp_path.resolve()), "task_records")
    monkeypatch.setitem(cache._LIVE, live_key, (dirty, 2))
    locked = threading.Event()
    errors = []

    def writer():
        try:
            with (
                cache._key_lock(live_key),
                sqlite3.connect(store.db_path(tmp_path)) as held,
            ):
                held.execute("BEGIN IMMEDIATE")
                held.execute(
                    "UPDATE projection_rows SET data = ? WHERE key = ? "
                    "AND section = ? AND row_key = ?",
                    (
                        json.dumps(dirty["task_records"]["P::T1"]),
                        "task_records",
                        "task_records",
                        "P::T1",
                    ),
                )
                held.execute(
                    "UPDATE card_task_rows SET data = ?",
                    (json.dumps({**record, "cost_usd": 999}),),
                )
                locked.set()
                time.sleep(10)
                held.rollback()
        except BaseException as exc:
            errors.append(exc)
            locked.set()

    worker = threading.Thread(target=writer)
    worker.start()
    try:
        assert locked.wait(2)
        assert not errors

        def read_cold():
            started = time.monotonic()
            committed = projections.get_projection(
                tmp_path, "task_records", committed=True
            )
            card = journal_tools.load_card(tmp_path, storage, element_id="HOST-001")
            return committed, card, time.monotonic() - started

        with ThreadPoolExecutor(1) as readers:
            committed, card, elapsed = readers.submit(read_cold).result(timeout=2)
        assert elapsed < 2
        assert worker.is_alive(), (
            "read must finish while the writer still holds its lock"
        )
        assert committed["task_records"]["P::T1"]["attempts"]["1"]["cost_usd"] == 0.25
        assert "error" not in card
        assert card["part_errors"] == {}
        assert card["content"] == "The element's own text."
        assert card["own"]["tasks"][0]["role"] == "coding"
        assert card["economics"] == {"cost_usd": 0.25, "tokens": 100}
    finally:
        worker.join(12)
    assert not worker.is_alive()
    assert not errors


@pytest.mark.usefixtures("identified_tool_caller")
@verifies(
    "COM-521",
    "COM-923",
    note="per-item stored id and merged flag; same-batch children re-pointed.",
)
async def test_write_elements_batch_ids_merged(tmp_path):
    """ """
    from src.agents.tools import write_elements_tool
    from src.config.methodology import load_methodology

    (tmp_path / "aspects").mkdir()
    storage = FilesystemStorage(tmp_path)
    methodology = load_methodology(SAMPLE_METHODOLOGY_PATH)

    def item(**kw):
        return {"aspect": "modules", "element_type": "module", "intent": "create", **kw}

    first = await write_elements_tool(
        storage, methodology, [item(id="MOD-001", title="Parent")]
    )
    assert first["written"] == 1
    kept = first["results"][0]
    assert kept["element_id"] == "MOD-001" and kept["merged"] is False

    second = await write_elements_tool(
        storage,
        methodology,
        [
            item(id="MOD-002", title="Parent"),
            item(id="MOD-003", title="Child", parent="MOD-002"),
        ],
    )
    merged, child = second["results"]
    assert merged["element_id"] == "MOD-001" and merged["merged"] is True
    assert storage.exists("MOD-002") is False
    assert child["merged"] is False and child["element_id"] == "MOD-003"
    assert storage.read_element("MOD-003").parent == "MOD-001"


def _kpi_project(tmp_path, **attrs):
    from src.storage.filesystem import shared_storage
    from src.storage.models import Element, ElementStatus

    base = {
        "formula": "count(duty, finding) over 1h",
        "window": "1h",
        "target": 5,
        "direction": "min",
        "tolerance": 0,
    }
    shared_storage(tmp_path).write_element(
        Element(
            aspect="metrics",
            element_type="kpi",
            id="KPI-001",
            title="k",
            status=ElementStatus.DRAFT,
            attributes={**base, **attrs},
        ),
        dedupe_by_title=False,
        intent="create",
    )


@verifies("COM-1744", "COM-1745", note="no samples: value None (not 0), no breach.")
def test_kpi_no_data(tmp_path):
    """"""
    from src.agents.questions import QuestionList
    from src.journal.reader import JournalReader
    from src.mcp.kpi import materialize_kpi_values

    _kpi_project(tmp_path, target=0.7, direction="max")
    kpis = materialize_kpi_values(tmp_path)
    assert kpis["KPI-001"]["value"] is None
    assert kpis["KPI-001"]["deviation"] is False
    events = list(JournalReader(tmp_path).iter_events(kinds=["kpi/value"]))
    assert len(events) == 1
    assert events[0].payload["value"] is None
    assert events[0].payload["breach"] is False
    assert not QuestionList(tmp_path).list_open()


@verifies("COM-1744", note="projection carries null and the UI says «no data yet».")
def test_kpi_no_data_display(tmp_path):
    """"""
    import json
    from pathlib import Path

    from src.mcp.kpi import materialize_kpi_values

    _kpi_project(tmp_path)
    materialize_kpi_values(tmp_path, samples_of=lambda _id, _since: [])
    proj = json.loads((tmp_path / "runtime" / "kpi_values.json").read_text())
    assert proj["kpis"]["KPI-001"]["value"] is None
    ui = Path(__file__).parent.parent / "packages/frontend/src/views/kpi/KpiViews.tsx"
    assert "no data yet" in ui.read_text(encoding="utf-8")


@verifies("COM-1744", note="one kpi/value per kpi element on a tick.")
def test_kpi_materialize_journals_value_per_kpi(tmp_path):
    """"""
    from src.journal.reader import JournalReader
    from src.mcp.kpi import materialize_kpi_values
    from src.storage.filesystem import shared_storage
    from src.storage.models import Element, ElementStatus

    _kpi_project(tmp_path)
    shared_storage(tmp_path).write_element(
        Element(
            aspect="metrics",
            element_type="kpi",
            id="KPI-002",
            title="k2",
            status=ElementStatus.DRAFT,
            attributes={
                "formula": "count(duty, finding) over 1h",
                "window": "1h",
                "target": 5,
                "direction": "min",
                "tolerance": 0,
            },
        ),
        dedupe_by_title=False,
        intent="create",
    )
    kpis = materialize_kpi_values(tmp_path, samples_of=lambda _id, _since: [3.0])
    assert set(kpis) == {"KPI-001", "KPI-002"}
    events = list(JournalReader(tmp_path).iter_events(kinds=["kpi/value"]))
    assert sorted(e.payload["kpi"] for e in events) == ["KPI-001", "KPI-002"]
    assert all(e.payload["value"] == 3.0 for e in events)


@verifies(
    "COM-1744",
    "COM-1745",
    note="target 0.7 over an empty window: None, no breach (A1).",
)
def test_kpi_no_data_empty_window(tmp_path):
    """"""
    from src.agents.questions import QuestionList
    from src.mcp.kpi import materialize_kpi_values, raise_kpi_breach

    _kpi_project(tmp_path, target=0.7, direction="max", active_when="always")
    kpis = materialize_kpi_values(tmp_path)
    assert kpis["KPI-001"]["value"] is None
    assert kpis["KPI-001"]["deviation"] is False
    assert raise_kpi_breach(tmp_path, kpis) == []
    assert not QuestionList(tmp_path).list_open()


@verifies("COM-1744", note="projection and card data say «no data yet», no 0 (E3).")
def test_kpi_no_data_display_text(tmp_path):
    """"""
    import json
    from pathlib import Path

    from src.mcp.kpi import materialize_kpi_values

    _kpi_project(tmp_path, target=0.7, direction="max")
    kpis = materialize_kpi_values(tmp_path, samples_of=lambda _id, _since: [])
    proj = json.loads((tmp_path / "runtime" / "kpi_values.json").read_text())
    for entry in (kpis["KPI-001"], proj["kpis"]["KPI-001"]):
        assert entry["display"] == "no data yet"
        assert entry["value"] is None and entry["value"] != 0
    ui = Path(__file__).parent.parent / "packages/frontend/src/views/kpi/KpiViews.tsx"
    assert "no data yet" in ui.read_text(encoding="utf-8")


@verifies("COM-1745", note="below the minimum no breach; active_when always lowers it.")
def test_kpi_min_samples(tmp_path):
    """"""
    from src.mcp.kpi import kpi_breach, materialize_kpi_values, min_samples

    attrs = {
        "window": "24h",
        "expected_rate_per_hour": 1,
        "target": 5,
        "direction": "min",
        "tolerance": 0,
    }
    assert min_samples(attrs) == 12
    assert kpi_breach(attrs, 99.0, 3) is False
    assert kpi_breach(attrs, 99.0, 12) is True
    assert kpi_breach({**attrs, "active_when": "always"}, 99.0, 1) is True
    _kpi_project(tmp_path, expected_rate_per_hour=4)
    kpis = materialize_kpi_values(tmp_path, samples_of=lambda _id, _since: [99.0])
    assert kpis["KPI-001"]["value"] == 99.0 and not kpis["KPI-001"]["deviation"]


@verifies(
    "COM-1745",
    note="a breach writes one loss entry and asks no question; a persisting one writes no second.",
)
def test_kpi_min_samples_breach_one_question(tmp_path):
    """"""
    from src.agents.questions import QuestionList
    from src.mcp.kpi import materialize_kpi_values, raise_kpi_breach, read_loss_ledger

    _kpi_project(tmp_path, active_when="always", owner_role="devops")
    for _ in range(2):
        kpis = materialize_kpi_values(tmp_path, samples_of=lambda _i, _s: [99.0])
        raise_kpi_breach(tmp_path, kpis)
    assert QuestionList(tmp_path).list_open() == []
    assert len(read_loss_ledger(tmp_path)) == 1


@verifies(
    "COM-1745",
    note="KPIs of one cause (formula, window, value) share one loss ledger entry.",
)
def test_kpi_breach_one_question_per_cause(tmp_path):
    """"""
    from src.agents.questions import QuestionList
    from src.mcp.kpi import raise_kpi_breach, read_loss_ledger

    def entry(formula, value=99.0, deviation=True):
        return {
            "title": "k",
            "formula": formula,
            "window": "1h",
            "value": value,
            "target": 5,
            "direction": "min",
            "owner_role": "devops",
            "deviation": deviation,
        }

    kpis = {
        "KPI-001": entry("count(duty, finding) over 1h"),
        "KPI-002": entry("count(duty,  finding) over 1h"),
        "KPI-003": entry("count(duty, decision) over 1h"),
        "KPI-004": entry("count(duty, finding) over 1h", value=None, deviation=False),
    }
    assert raise_kpi_breach(tmp_path, kpis) == ["KPI-001", "KPI-002", "KPI-003"]
    assert (
        raise_kpi_breach(tmp_path, kpis) == []
    )  # a persisting breach records nothing new
    assert QuestionList(tmp_path).list_open() == []
    ledger = read_loss_ledger(tmp_path)
    assert len(ledger) == 2
    assert any(e["kpis"] == ["KPI-001", "KPI-002"] for e in ledger)
    assert any(e["kpis"] == ["KPI-003"] for e in ledger)


def _lagging_card_store(tmp_path: Path, monkeypatch, elements: int, tasks: int):
    """A store whose card rows lag, with the four projections stored as rows."""
    from src.journal import store
    from src.journal.models import JournalEvent
    from src.journal.projections.cache import ProjectionCache
    from src.journal.projections.element_versions import ElementVersionsProjection
    from src.mcp import journal_tools

    monkeypatch.setattr(
        ElementVersionsProjection, "count_owner_versions", lambda *a: None
    )
    store.append_event(
        tmp_path,
        JournalEvent(
            seq=1,
            ts="2030-01-01T00:00:00Z",
            kind="element/changed",
            elements=["E-1"],
            payload={"project": tmp_path.name, "element_id": "E-1", "action": "update"},
        ),
    )
    per_plan = max(tasks // elements, 1)
    ids = {e: [f"P{e}::{t}" for t in range(per_plan)] for e in range(elements)}
    states = {
        "delivery_state": {
            "version": 1,
            "elements": {f"E-{e}": {"plan_id": f"P{e}"} for e in range(elements)},
            "plans": {f"P{e}": {"status": "x"} for e in range(elements)},
        },
        "element_versions": {
            "version": 1,
            "elements": {
                f"E-{e}": {"versions": [{"ts": str(e)}]} for e in range(elements)
            },
        },
        "card_details": {
            "version": 1,
            "elements": {f"E-{e}": {} for e in range(elements)},
            "plans": {f"P{e}": {"1": {"goal": "g"}} for e in range(elements)},
            "attempt_ts": {t: {"1": "2030-01-01"} for v in ids.values() for t in v},
        },
        "task_records": {
            "version": 1,
            "plan_index": {f"P{e}": v for e, v in ids.items()},
            "task_last_ts": {t: "2030-01-01" for v in ids.values() for t in v},
            "task_records": {
                t: {"attempts": {"1": {"attempt": 1, "cost_usd": 1.0}}}
                for v in ids.values()
                for t in v
            },
        },
    }
    conn = store.connect(tmp_path, create=False)
    try:
        cache = ProjectionCache(tmp_path)
        for key, state in states.items():
            cache._save_rows(conn, key, state, 1)
        conn.execute("DELETE FROM journal_meta WHERE key = 'card_rows_seq'")
        conn.commit()
    finally:
        conn.close()

    class _Stored:
        def initial(self) -> dict:
            return {"version": 1}

    monkeypatch.setattr(
        journal_tools,
        "get_merged_projections",
        lambda: dict.fromkeys(states, _Stored()),
    )

    def whole(*_a, **_k):
        raise AssertionError("a whole projection was loaded for one card")

    monkeypatch.setattr(journal_tools, "projection_get", whole)
    return per_plan


@verifies("COM-2722", note="A2: a lagging card is read by key; rows read do not grow.")
def test_card_slice_lagging_reads_by_key(tmp_path: Path, monkeypatch) -> None:
    """"""
    from src.journal.projections import cache
    from src.mcp import journal_tools

    read: list[int] = []
    queried: list[tuple[str, str, list[str]]] = []
    real = cache.read_projection_rows

    def counting(project_path, key, section, row_keys):
        keys = list(row_keys)
        queried.append((key, section, keys))
        found = real(project_path, key, section, keys)
        read.append(len(found))
        return found

    monkeypatch.setattr(cache, "read_projection_rows", counting)
    by_key_calls = 0
    real_by_key = journal_tools.read_card_slice_by_key

    def spy_by_key(*args, **kwargs):
        nonlocal by_key_calls
        by_key_calls += 1
        return real_by_key(*args, **kwargs)

    monkeypatch.setattr(journal_tools, "read_card_slice_by_key", spy_by_key)
    totals = []
    for size, sub in ((3, "small"), (30, "large")):
        path = tmp_path / sub
        path.mkdir()
        per_plan = _lagging_card_store(path, monkeypatch, size, size * 4)
        read.clear()
        queried.clear()
        got = journal_tools.read_card_slice(path, element_id="E-1", since="")
        assert got["plan_id"] == "P1"
        assert got["versions"] == [{"ts": "1"}]
        assert got["facts"] == {"1": {"goal": "g"}}
        assert got["plan"] == {"status": "x"}
        assert got["costs"] == [1.0] * per_plan
        assert not got["part_errors"]
        allowed = {"E-1", "P1", *(f"P1::{i}" for i in range(per_plan))}
        assert queried
        for _key, _section, keys in queried:
            assert set(keys) <= allowed
        totals.append(sum(read))
    assert by_key_calls == 2
    assert totals[0] == totals[1]


@verifies("COM-2722", note="A3: the lagging card answers in 2 s on a big store.")
def test_load_card_5000_elements_70000_tasks(tmp_path: Path, monkeypatch) -> None:
    """"""
    import time

    from src.mcp import journal_tools

    storage = _make_storage(tmp_path)
    storage.write_element(
        Element(
            id="E-42",
            aspect="implementation",
            element_type="host",
            title="Element 42",
            status=ElementStatus.CONFIRMED,
        )
    )
    _lagging_card_store(tmp_path, monkeypatch, 5000, 70000)
    started = time.monotonic()
    card = journal_tools.load_card(tmp_path, storage, element_id="E-42", window="all")
    assert time.monotonic() - started < 2.0
    assert card["available"] is True
    assert card["own"]["plan"]["plan_id"] == "P42"
    assert card["economics"]["cost_usd"] == 14.0
    assert not card["part_errors"]


@verifies("COM-915", note="the owner feed decodes only the new tail.")
def test_inbox_feed_health_no_full_window_or_projection_copy(
    tmp_path: Path, monkeypatch
) -> None:
    """An inbox call with ``answered_since`` decodes no refusal notice twice; a
    since older than the cache holds is still answered in full."""
    from datetime import UTC, datetime, timedelta

    from src.journal import seq_cache, store
    from src.journal.reader import JournalReader
    from src.mcp.journal_tools import inbox

    kind = "analysis/apply-refused"

    def ago(**span: int) -> str:
        ts = datetime.now(UTC) - timedelta(**span)
        return ts.isoformat(timespec="milliseconds").replace("+00:00", "Z")

    def insert(ts: str, source: str) -> None:
        seq = store.last_seq(tmp_path) + 1
        event = {"seq": seq, "ts": ts, "kind": kind, "payload": {"source": source}}
        conn = store.connect(tmp_path)
        conn.execute(
            "INSERT INTO journal_events (seq, ts, data) VALUES (?, ?, ?)",
            (seq, ts, json.dumps(event)),
        )
        conn.commit()

    def notices(since: str) -> list[str]:
        return [
            n["source_id"] for n in inbox(tmp_path, answered_since=since)["notices"]
        ]

    _make_storage(tmp_path)
    seq_cache.invalidate()
    try:
        writer = JournalWriter(tmp_path)
        writer.append("tool/call", {})
        insert(ago(days=10), "SRC-OLD")
        insert(ago(hours=30), "SRC-DAY")
        insert(ago(hours=1), "SRC-NEW")
        assert notices(ago(hours=24)) == ["SRC-NEW"]

        decoded: list[int] = []
        read = JournalReader.iter_events

        def counting(self, **filters):
            for event in read(self, **filters):
                decoded.append(event.seq)
                yield event

        monkeypatch.setattr(JournalReader, "iter_events", counting)
        # The page moves its since on every call: nothing is decoded again.
        assert notices(ago(hours=23)) == ["SRC-NEW"]
        assert notices(ago(hours=40)) == ["SRC-DAY", "SRC-NEW"]
        assert decoded == []

        insert(ago(minutes=1), "SRC-TAIL")
        assert notices(ago(hours=24)) == ["SRC-NEW", "SRC-TAIL"]
        assert decoded == [store.last_seq(tmp_path)]

        every = ["SRC-OLD", "SRC-DAY", "SRC-NEW", "SRC-TAIL"]
        assert notices(ago(days=20)) == every
    finally:
        seq_cache.invalidate()


@verifies("COM-2871", note="#AC-1 — a repeat call decodes only the new tail.")
def test_health_no_full_window_or_projection_copy(tmp_path: Path, monkeypatch) -> None:
    """With the delivery plugin loaded, a repeat agent_health call after
    unrelated appends decodes only the new events and deep-copies no whole
    projection; its figures equal those of a full read."""
    import copy
    import sys

    from src import tracing
    from src.extensions.points import NullExtension
    from src.extensions.registry import get_extension
    from src.journal import seq_cache, store
    from src.journal.models import JournalEvent
    from src.journal.projections import cache, save_projection
    from src.mcp import registry_tools
    from tests.needs_plugin import plugin_or_skip
    from tests.test_mcp_registry_tools import _install_example_agents_yaml

    retry_state = plugin_or_skip("delivery.release_retry", "release_retry_state")
    assert not isinstance(get_extension("delivery"), NullExtension)
    # Not by the plugin lookup: a plugin without the kept fold must fail, not skip.
    retry_folds = sys.modules[retry_state.__module__]._RETRY_FOLDS

    def forget() -> None:
        """Drop every in-process read memo, as a fresh process would."""
        seq_cache.invalidate()
        registry_tools._PROFILE_FOLDS.clear()
        retry_folds.clear()
        cache._LIVE.clear()
        cache._READ_VIEWS.clear()

    _make_storage(tmp_path)
    _install_example_agents_yaml(tmp_path)
    writer = JournalWriter(tmp_path)
    agents = ["coder-1", "qa-1", *(f"worker-{i}" for i in range(20))]
    # One event of each kind a health figure is folded from, the plugin's included.
    sources: list[tuple[str, dict]] = [
        (_PROFILE_DECISION, {"profile": "reasoning", "decision": "used"}),
        ("evaluation/run", {"quality": "pass"}),
        ("delivery/blue-promotion-failed", {"reason": "r", "detail": "d"}),
        ("delivery/workers-slots-started", {"role": "coding", "configured_slots": 2}),
        ("ops/git-objects", {"size": 1}),
        ("deploy/failed", {"host": "HOST-001"}),
        ("verify/criterion-started", {"host": "HOST-001", "ref": "COM-1#AC-1"}),
        ("worker/permit-timeout", {"held": True}),
    ]

    def append_window(count: int) -> None:
        for _ in range(count):
            for agent in agents:
                writer.append("llm/call-finished", {"prompt_tokens": 5}, agent=agent)
            for kind, payload in sources:
                writer.append(kind, payload)

    def figures(health: dict) -> dict:
        """The journal's figures: none read from this process, machine or clock."""
        kept = {
            key: health[key]
            for key in (
                "agents",
                "git_objects",
                "deterministic_failure_share",
                "hosts",
                "role_slots",
                "blue_revision",
            )
        }
        retry = dict(health["release_retry_state"])
        retry.pop("next_attempt_at")  # relative to the clock of the call
        return json.loads(json.dumps({**kept, "release_retry_state": retry}))

    # A slow machine must not let a memo outlive the journal seq it was folded at.
    monkeypatch.setattr(seq_cache, "SLOW_BUILD_S", float("inf"))
    forget()
    try:
        append_window(20)
        save_projection(tmp_path, "agent_stats")
        forget()  # a reading process: only the stored checkpoint
        # The telemetry of a call would be new events to read.
        tracing.drain_op_events()
        monkeypatch.setattr(tracing, "emit_op_event", lambda *a, **k: None)
        append_window(2)  # a tail past the checkpoint
        registry_tools.agent_health(tmp_path)

        decoded: list[int] = []
        select, construct = store._select_events, JournalEvent.model_construct

        def counting_select(*args, **kwargs):
            found = select(*args, **kwargs)
            decoded.extend(e["seq"] if isinstance(e, dict) else e.seq for e in found)
            return found

        def counting_construct(*args, **values):
            decoded.append(values["seq"])
            return construct(*args, **values)

        copied: list[object] = []
        deepcopy = copy.deepcopy

        def counting_copy(value, memo=None, *args):
            if memo is None:
                copied.append(value)
            return deepcopy(value, memo, *args)

        monkeypatch.setattr(store, "_select_events", counting_select)
        monkeypatch.setattr(JournalEvent, "model_construct", counting_construct)
        monkeypatch.setattr(copy, "deepcopy", counting_copy)

        # Unrelated events first, then one of every kind the figures come from.
        appends: list[tuple[str, dict, str | None]] = [
            ("tool/call", {}, None),
            ("engine/rule-ran", {"rule": "r"}, None),
            ("llm/call-finished", {"prompt_tokens": 7}, "coder-1"),
            *((kind, payload, None) for kind, payload in sources),
        ]
        for kind, payload, agent in appends:
            seen = store.last_seq(tmp_path)
            writer.append(kind, payload, agent=agent)
            assert store.last_seq(tmp_path) == seen + 1
            decoded.clear()
            copied.clear()
            registry_tools.agent_health(tmp_path)
            assert set(decoded) == {seen + 1}, (kind, sorted(set(decoded)))
            # At most the one agent entry the new event changes is copied.
            assert len(copied) == (1 if agent else 0), (kind, copied)
            assert all("calls" in entry for entry in copied), (kind, copied)

        # Several events between two calls: exactly that tail.
        seen = store.last_seq(tmp_path)
        append_window(1)
        head = store.last_seq(tmp_path)
        decoded.clear()
        copied.clear()
        repeat = registry_tools.agent_health(tmp_path)
        assert set(decoded) == set(range(seen + 1, head + 1))
        assert len(copied) == len(agents), copied
        assert all("calls" in entry for entry in copied), copied

        # Without new events nothing is decoded or copied.
        decoded.clear()
        copied.clear()
        assert figures(registry_tools.agent_health(tmp_path)) == figures(repeat)
        assert decoded == [] and copied == []

        # A full read: no memo and no stored checkpoint.
        forget()
        conn = store.connect(tmp_path)
        conn.execute("DELETE FROM journal_projections WHERE slot = 'agent_stats'")
        conn.commit()
        full = registry_tools.agent_health(tmp_path)
        assert set(range(1, head + 1)) <= set(decoded)
        assert figures(full) == figures(repeat)
        # The figures are those of the events appended, the plugin's included.
        assert repeat["agents"]["coder-1"]["calls"] == 24
        assert repeat["release_retry_state"]["identical_refusals"] == 24
        assert repeat["deterministic_failure_share"]["verifications"] == 24
        assert repeat["role_slots"]["roles"]["coding"]["configured"] == 2
    finally:
        forget()


@verifies(
    "COM-1744",
    note="single kpi/value series under element id, projection-based read without journal scan, and draft KPIs leave draft status.",
)
def test_kpi_single_series_under_element_id(tmp_path, monkeypatch):
    """"""
    import json

    from src.journal.projections import save_projection
    from src.journal.reader import JournalReader
    from src.journal.writer import JournalWriter
    from src.mcp.kpi import materialize_kpi_values
    from src.roles.self_improvement import define_role_kpis
    from src.storage.filesystem import shared_storage
    from src.storage.models import ElementStatus

    _kpi_project(tmp_path, target=10, direction="min")
    storage = shared_storage(tmp_path)
    assert storage.read_element("KPI-001").status == ElementStatus.DRAFT

    writer = JournalWriter(tmp_path)
    writer.append("kpi/sample", {"kpi": "KPI-001", "value": 4.0})
    writer.append("kpi/sample", {"kpi": "KPI-001", "value": 6.0})
    writer.append("engine/sweep-profile", {"cycle_s": 2.5}, agent="ops")

    # Materialize the kpi_samples projection so read-time evaluation does not scan the journal.
    save_projection(tmp_path, "kpi_samples")

    def _forbid_scan(*_args, **_kwargs):
        raise AssertionError("materialize_kpi_values must not scan the journal on read")

    monkeypatch.setattr(JournalReader, "iter_events", _forbid_scan)
    kpis = materialize_kpi_values(tmp_path)
    monkeypatch.undo()

    assert kpis["KPI-001"]["value"] == 5.0
    assert kpis["KPI-001"]["samples"] == 2
    assert storage.read_element("KPI-001").status != ElementStatus.DRAFT

    # Role KPIs also journal kpi/value under their own KPI id in the same series.
    define_role_kpis(tmp_path, "operator")
    events = list(JournalReader(tmp_path).iter_events(kinds=["kpi/value"]))
    emitted_ids = {e.payload["kpi"] for e in events}
    assert "KPI-001" in emitted_ids
    assert "KPI-operator-sweep_cycle_time" in emitted_ids
    assert all(
        isinstance(e.payload.get("kpi"), str) and e.payload["kpi"].startswith("KPI-")
        for e in events
    )

    proj = json.loads(
        (tmp_path / "runtime" / "kpi_values.json").read_text(encoding="utf-8")
    )
    assert proj["kpis"]["KPI-001"]["value"] == 5.0


@verifies(
    "COM-1744",
    note="materialize_kpi_values watches targetless max/min KPIs against a good-direction-only trailing baseline.",
)
def test_kpi_materialize_trailing_baseline_without_target(tmp_path):
    """"""
    from src.mcp.kpi import materialize_kpi_values
    from src.storage.filesystem import shared_storage
    from src.storage.models import Element, ElementStatus

    _kpi_project(tmp_path, target=None, direction="max", tolerance=0)
    shared_storage(tmp_path).write_element(
        Element(
            aspect="metrics",
            element_type="kpi",
            id="KPI-002",
            title="minimise without target",
            status=ElementStatus.DRAFT,
            attributes={
                "formula": "count(duty, finding) over 1h",
                "window": "1h",
                "direction": "min",
                "tolerance": 0,
            },
        ),
        dedupe_by_title=False,
        intent="create",
    )

    t1 = materialize_kpi_values(
        tmp_path,
        samples_of=lambda kpi_id, _since: [10.0] if kpi_id == "KPI-001" else [20.0],
    )
    assert (
        t1["KPI-001"]["target"] is None and t1["KPI-001"]["trailing_baseline"] == 10.0
    )
    assert t1["KPI-001"]["deviation"] is False
    assert (
        t1["KPI-002"]["target"] is None and t1["KPI-002"]["trailing_baseline"] == 20.0
    )
    assert t1["KPI-002"]["deviation"] is False

    # Improving values: no deviation, baseline moves in the good direction.
    t2 = materialize_kpi_values(
        tmp_path,
        samples_of=lambda kpi_id, _since: [15.0] if kpi_id == "KPI-001" else [12.0],
    )
    assert (
        t2["KPI-001"]["deviation"] is False
        and t2["KPI-001"]["trailing_baseline"] == 15.0
    )
    assert (
        t2["KPI-002"]["deviation"] is False
        and t2["KPI-002"]["trailing_baseline"] == 12.0
    )

    # Worsening values: deviation raised, baseline stays at the better level.
    t3 = materialize_kpi_values(
        tmp_path,
        samples_of=lambda kpi_id, _since: [11.0] if kpi_id == "KPI-001" else [16.0],
    )
    assert (
        t3["KPI-001"]["deviation"] is True
        and t3["KPI-001"]["trailing_baseline"] == 15.0
    )
    assert (
        t3["KPI-002"]["deviation"] is True
        and t3["KPI-002"]["trailing_baseline"] == 12.0
    )


class TestFlowProjection:
    """COM-2883: incremental flow projection registration, stages, stage times,
    waits-for, coder/verification outcome classes, and non-scanning reads.
    """

    @verifies("COM-2883")
    def test_flow_projection_stages_times_and_waits_for(self, tmp_path: Path) -> None:
        from datetime import UTC, datetime, timedelta

        from src.hooks import get_plugins
        from src.journal.projections import get_merged_projections
        from tests.needs_plugin import plugin_or_skip

        get_plugins()
        flow_stages = plugin_or_skip("journal_proj_flow", "FLOW_STAGES")
        update_flow = plugin_or_skip("journal_proj_flow", "update_flow_projection")
        read_flow = plugin_or_skip("journal_proj_flow", "read_flow_projection")

        assert "flow" in get_merged_projections()

        base = datetime(2026, 12, 2, 9, 0, 0, tzinfo=UTC)

        def ts(offset_s: int) -> str:
            return (
                (base + timedelta(seconds=offset_s)).isoformat().replace("+00:00", "Z")
            )

        writer = JournalWriter(tmp_path)
        steps = [
            (
                0,
                "element/approved",
                {"element_id": "REQ-1"},
                "waiting_for_analysis",
                "analyst",
            ),
            (
                30,
                "delegation/start",
                {"element_id": "REQ-1", "assignee": "analyst"},
                "analysis",
                None,
            ),
            (
                90,
                "analysis/applied",
                {"element_ids": ["REQ-1"]},
                "waiting_for_plan",
                "planner",
            ),
            (
                150,
                "plan/applied",
                {
                    "plan_id": "PLAN-1",
                    "element_ids": ["REQ-1"],
                    "tasks": [{"id": "T1"}],
                },
                "waiting_for_coder",
                "coder",
            ),
            (
                210,
                "task/claimed",
                {"task_id": "PLAN-1::T1", "role": "coder"},
                "coding",
                None,
            ),
            (
                330,
                "task/done_gate",
                {"task_id": "PLAN-1::T1", "plan_id": "PLAN-1"},
                "done_gate",
                "coder_done_gate",
            ),
            (
                360,
                "gate/decision",
                {
                    "gate": "coder_done",
                    "outcome": "pass",
                    "task_id": "PLAN-1::T1",
                    "plan_id": "PLAN-1",
                },
                "waiting_for_verification",
                "tester",
            ),
            (
                420,
                "task/claimed",
                {"task_id": "PLAN-1::verify", "role": "tester"},
                "verification",
                None,
            ),
            (
                540,
                "task/verify",
                {"task_id": "PLAN-1::verify", "plan_id": "PLAN-1", "verdict": "pass"},
                "waiting_for_promotion",
                "promotion",
            ),
        ]
        for offset, kind, payload, expected_stage, expected_wait in steps:
            writer.append(kind, payload, elements=["REQ-1"], ts=ts(offset))
            state = update_flow(tmp_path)
            entry = state["elements"]["REQ-1"]
            assert entry["stage"] == expected_stage
            assert entry["waits_for"] == expected_wait

        # Check live time_in_stage_s via as_of before promotion.
        in_wait = read_flow(tmp_path, as_of=ts(600), element_id="REQ-1")
        assert in_wait is not None
        assert in_wait["time_in_stage_s"] == 60.0

        # Promote to finalize waiting_for_promotion duration.
        writer.append(
            "delivery/blue-revision-promoted",
            {"element_ids": ["REQ-1"], "plan_id": "PLAN-1"},
            elements=["REQ-1"],
            ts=ts(640),
        )
        final = update_flow(tmp_path)["elements"]["REQ-1"]
        assert final["stage"] == "promoted"
        assert final["waits_for"] is None
        assert tuple(final["stage_times_s"].keys()) == flow_stages
        assert final["stage_times_s"] == {
            "waiting_for_analysis": 30.0,
            "analysis": 60.0,
            "waiting_for_plan": 60.0,
            "waiting_for_coder": 60.0,
            "coding": 120.0,
            "done_gate": 30.0,
            "waiting_for_verification": 60.0,
            "verification": 120.0,
            "waiting_for_promotion": 100.0,
        }

    @verifies("COM-2883")
    def test_flow_projection_outcome_classes_and_no_journal_scan(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        from datetime import UTC, datetime, timedelta

        from src.hooks import get_plugins
        from src.journal import store
        from src.journal.models import JournalEvent
        from src.journal.projections import cache as proj_cache
        from src.journal.reader import JournalReader
        from src.mcp.journal_tools import projection_get
        from tests.needs_plugin import plugin_or_skip

        get_plugins()
        outcome_classes = plugin_or_skip("journal_proj_flow", "OUTCOME_CLASSES")
        update_flow = plugin_or_skip("journal_proj_flow", "update_flow_projection")
        read_flow = plugin_or_skip("journal_proj_flow", "read_flow_projection")

        _make_storage(tmp_path)
        base = datetime(2026, 12, 2, 12, 0, 0, tzinfo=UTC)

        def ts(offset_s: int) -> str:
            return (
                (base + timedelta(seconds=offset_s)).isoformat().replace("+00:00", "Z")
            )

        writer = JournalWriter(tmp_path)
        t = 0
        writer.append(
            "plan/applied",
            {"plan_id": "PLAN-10", "element_ids": ["REQ-10"], "tasks": [{"id": "T1"}]},
            elements=["REQ-10"],
            ts=ts(t),
        )

        # Exercise all 9 outcome classes for coder attempts.
        coder_events = [
            ("task/done", {"role": "coder"}),
            ("gate/decision", {"gate": "coder_done_no_edit", "outcome": "refuse"}),
            (
                "task/failed",
                {"role": "coder", "failure_class": "concurrent_change_refused"},
            ),
            (
                "gate/decision",
                {"gate": "coder_done", "outcome": "refuse", "reason": "gate refusal"},
            ),
            (
                "provider/run_failure",
                {"role": "coder", "provider_failure_class": "http_502"},
            ),
            ("task/failed", {"role": "coder", "stop_reason": "time_limit"}),
            ("task/failed", {"role": "coder", "failure_class": "failed_criterion"}),
            ("task/failed", {"role": "coder", "failure_class": "unverifiable"}),
        ]
        for kind, extra in coder_events:
            t += 10
            writer.append(
                "task/claimed",
                {"task_id": "PLAN-10::T1", "role": "coder"},
                elements=["REQ-10"],
                agent="coder",
                ts=ts(t),
            )
            t += 20
            writer.append(
                kind,
                {"task_id": "PLAN-10::T1", "plan_id": "PLAN-10", **extra},
                elements=["REQ-10"],
                agent="coder",
                ts=ts(t),
            )

        # In-flight coder attempt + verification superseded by a newer plan.
        t += 10
        writer.append(
            "task/claimed",
            {"task_id": "PLAN-10::T1", "role": "coder"},
            elements=["REQ-10"],
            agent="coder",
            ts=ts(t),
        )
        writer.append(
            "plan/verify_attempted",
            {"plan_id": "PLAN-10", "task_id": "PLAN-10::verify"},
            elements=["REQ-10"],
            agent="tester",
            ts=ts(t),
        )
        t += 15
        writer.append(
            "plan/superseded",
            {"plan_id": "PLAN-10", "superseded_by": "PLAN-11"},
            elements=["REQ-10"],
            ts=ts(t),
        )

        # Exercise remaining 8 outcome classes for verification on PLAN-11.
        t += 10
        writer.append(
            "plan/applied",
            {"plan_id": "PLAN-11", "element_ids": ["REQ-10"], "tasks": [{"id": "T1"}]},
            elements=["REQ-10"],
            ts=ts(t),
        )
        verify_events = [
            ("task/verify", {"verdict": "pass"}),
            ("task/verify", {"verdict": "fail", "failed_ac": ["AC-1"]}),
            ("criterion/unverifiable", {"reason": "missing harness"}),
            (
                "provider/run_failure",
                {"role": "tester", "provider_failure_class": "overloaded"},
            ),
            ("task/failed", {"role": "tester", "stop_reason": "timeout"}),
            ("task/failed", {"role": "tester", "failure_class": "gate_refusal"}),
            (
                "task/failed",
                {"role": "tester", "failure_class": "concurrent_change_refused"},
            ),
            ("task/failed", {"role": "tester", "failure_class": "no_file_edits"}),
        ]
        for kind, extra in verify_events:
            t += 10
            writer.append(
                "plan/verify_attempted",
                {"plan_id": "PLAN-11", "task_id": "PLAN-11::verify"},
                elements=["REQ-10"],
                agent="tester",
                ts=ts(t),
            )
            t += 15
            writer.append(
                kind,
                {"plan_id": "PLAN-11", "task_id": "PLAN-11::verify", **extra},
                elements=["REQ-10"],
                agent="tester",
                ts=ts(t),
            )

        materialized = update_flow(tmp_path)
        materialized_seq = materialized["last_seq"]

        # Append an unfolded event and drop in-process caches to prove reads serve
        # solely from the materialized projection without scanning journal_events.
        writer.append(
            "element/approved",
            {"element_id": "REQ-LATER"},
            elements=["REQ-LATER"],
            ts=ts(t + 60),
        )
        proj_cache._LIVE.clear()
        proj_cache._READ_VIEWS.clear()

        def _forbid_scan(*_args, **_kwargs):
            raise AssertionError("flow projection read must not scan the journal")

        monkeypatch.setattr(JournalReader, "iter_events", _forbid_scan)
        monkeypatch.setattr(JournalReader, "tail", _forbid_scan)
        monkeypatch.setattr(store, "_select_events", _forbid_scan)
        monkeypatch.setattr(JournalEvent, "model_construct", _forbid_scan)

        snapshot = read_flow(tmp_path)
        assert snapshot is not None
        assert snapshot["last_seq"] == materialized_seq
        assert "REQ-LATER" not in snapshot["elements"]
        for cls in outcome_classes:
            assert snapshot["outcome_counts"]["coder"][cls] >= 1, cls
            assert snapshot["outcome_counts"]["verification"][cls] >= 1, cls

        # Committed MCP projection_get("flow") also serves without scanning the journal.
        mcp_committed = projection_get(tmp_path, key="flow", committed=True)
        assert "error" not in mcp_committed
        assert mcp_committed["last_seq"] == materialized_seq
        assert mcp_committed["state"]["outcome_counts"] == snapshot["outcome_counts"]


@verifies("COM-1744", "COM-1745")
def test_duty_service_does_not_overwrite_kpi_values(tmp_path, monkeypatch):
    """Single-writer ownership keeps runtime/kpi_values.json and breach_open intact across duty passes."""
    import json
    from datetime import UTC, datetime, timedelta

    from src.agents import duty_service
    from src.agents.duty_service import run_resident_duty_pass
    from src.agents.questions import QuestionList
    from src.extensions import register_extension, registry
    from src.journal.projections import save_projection
    from src.journal.reader import JournalReader
    from src.journal.writer import JournalWriter
    from src.mcp.kpi import materialize_kpi_values, raise_kpi_breach

    (tmp_path / "project.yaml").write_text("key: kpi-single-writer\n", encoding="utf-8")
    monkeypatch.setattr("src.tracing._process_project", tmp_path)
    _kpi_project(
        tmp_path,
        target=0.05,
        direction="min",
        owner_role="devops",
        active_when="always",
    )

    now_dt = datetime(2026, 12, 5, 15, 0, tzinfo=UTC)
    seeded_doc = {
        "computed_at": now_dt.isoformat(),
        "kpis": {
            "KPI-001": {
                "title": "k",
                "value": 0.1304,
                "samples": 23,
                "window": "1h",
                "computed_at": now_dt.isoformat(),
                "target": 0.05,
                "direction": "min",
                "tolerance": 0,
                "deviation": True,
                "breach_open": True,
                "owner_role": "devops",
            }
        },
    }
    kpi_path = tmp_path / "runtime" / "kpi_values.json"
    kpi_path.parent.mkdir(parents=True, exist_ok=True)
    kpi_path.write_text(json.dumps(seeded_doc, indent=2), encoding="utf-8")
    before_text = kpi_path.read_text(encoding="utf-8")

    class StubOps:
        def record_event(self, project_root, event):
            return None

    class StubDelivery:
        def duty_snapshot(self, _project):
            return {"queues": {}, "rows": [], "findings": [], "remedies": []}

        def duty_subject_state(self, *_args):
            return {}

        def execute_duty_remedy(self, *_args):
            return None

    monkeypatch.setattr(registry, "_registered", dict(registry._registered))
    monkeypatch.setattr(registry, "_refused", dict(registry._refused))
    monkeypatch.setattr(registry, "_discovery_attempted", True)
    register_extension("ops", StubOps())
    monkeypatch.setattr(
        duty_service,
        "get_extension",
        lambda point: (
            StubDelivery() if point == "delivery" else registry.get_extension(point)
        ),
    )

    # 1. With the ops extension active, resident duty passes never overwrite runtime/kpi_values.json.
    run_resident_duty_pass(tmp_path, now=now_dt.timestamp())
    run_resident_duty_pass(tmp_path, now=now_dt.timestamp() + 60.0)
    assert kpi_path.read_text(encoding="utf-8") == before_text
    stored = json.loads(kpi_path.read_text(encoding="utf-8"))["kpis"]["KPI-001"]
    assert stored["value"] == 0.1304
    assert stored["samples"] == 23
    assert stored["deviation"] is True
    assert stored["breach_open"] is True
    assert list(JournalReader(tmp_path).iter_events(kinds=["kpi/value"])) == []
    assert QuestionList(tmp_path).list_open() == []

    # 2. Even without the ops extension (empty or stale-only kpi_samples), materialize_kpi_values
    #    and run_resident_duty_pass preserve existing KPI values and open breach state.
    registry._registered.pop("ops", None)
    run_resident_duty_pass(tmp_path, now=now_dt.timestamp() + 120.0)
    assert kpi_path.read_text(encoding="utf-8") == before_text
    assert QuestionList(tmp_path).list_open() == []

    # Stale sample outside KPI-001's 1h window also leaves stored values and breach_open untouched.
    stale_ts = (now_dt - timedelta(hours=5)).isoformat().replace("+00:00", "Z")
    JournalWriter(tmp_path).append(
        "kpi/sample", {"kpi": "KPI-001", "value": 99.0}, ts=stale_ts
    )
    save_projection(tmp_path, "kpi_samples")
    preserved = materialize_kpi_values(tmp_path, now=now_dt)
    assert preserved["KPI-001"]["value"] == 0.1304
    assert preserved["KPI-001"]["samples"] == 23
    assert preserved["KPI-001"]["breach_open"] is True
    assert kpi_path.read_text(encoding="utf-8") == before_text
    assert raise_kpi_breach(tmp_path, preserved) == []
    assert QuestionList(tmp_path).list_open() == []


@verifies("COM-2893", "COM-2893.summarize_card_live_evidence")
def test_load_card_live_evidence_and_state_coverage(tmp_path: Path, monkeypatch):
    """load_card returns declared live signal, last live observation, overdue waiting,
    and per-state live coverage across two operations with unmarked states as not observed."""
    import json
    from datetime import UTC, datetime, timedelta

    from src import tracing
    from src.code_index.bindings import refresh_held_index
    from src.journal.store import connect_op_store
    from src.journal.writer import JournalWriter
    from src.mcp.journal_tools import load_card
    from src.services.observation_marks import record_observation_marks

    storage = _make_storage(tmp_path)
    now = datetime.now(UTC).replace(microsecond=0)

    def iso(dt: datetime) -> str:
        return dt.isoformat().replace("+00:00", "Z")

    # Declare two operations for COM-9991 and one operation for COM-9992 in project code
    # and register them in the process so current_code_fingerprint resolves them.
    src_dir = tmp_path / "src"
    src_dir.mkdir(parents=True, exist_ok=True)
    (src_dir / "ops.py").write_text(
        "from src.tracing import implements\n\n"
        '@implements("COM-9991.first")\n'
        "def first():\n"
        '    return "ok"\n\n'
        '@implements("COM-9991.second")\n'
        "def second():\n"
        '    return "ok"\n\n'
        '@implements("COM-9992.sync")\n'
        "def sync():\n"
        '    return "ok"\n',
        encoding="utf-8",
    )
    refresh_held_index(tmp_path)

    def _first():
        return "first"

    def _second():
        return "second"

    def _sync():
        return "sync"

    monkeypatch.setattr(tracing, "_model_has_operation", lambda e, o: True)
    monkeypatch.setattr(tracing, "_model_has_element", lambda *a, **k: True)
    tracing.implements("COM-9991.first")(_first)
    tracing.implements("COM-9991.second")(_second)
    tracing.implements("COM-9992.sync")(_sync)

    try:
        fp_first = tracing.current_code_fingerprint("COM-9991.first")
        fp_second = tracing.current_code_fingerprint("COM-9991.second")
        fp_sync = tracing.current_code_fingerprint("COM-9992.sync")
        assert fp_first and fp_second and fp_sync

        storage.write_element(
            Element(
                id="COM-9991",
                aspect="modules",
                element_type="component",
                title="Two-op observed component",
                status=ElementStatus.TESTED,
                attributes={"tested_at": iso(now - timedelta(hours=3))},
            )
        )
        storage.write_element(
            Element(
                id="COM-9992",
                aspect="modules",
                element_type="component",
                title="Overdue waiting component",
                status=ElementStatus.TESTED,
                attributes={"tested_at": iso(now - timedelta(hours=4))},
            )
        )

        writer = JournalWriter(tmp_path)
        promo_1_ts = iso(now - timedelta(hours=2))
        writer.append(
            "delivery/blue-promoted",
            {
                "element_ids": ["COM-9991"],
                "revision": "rev-42",
                "host": "HOST-prod",
            },
            ts=promo_1_ts,
        )

        # Record op events in the operation event store:
        # - COM-9991.first: live ok + live empty (no refused)
        # - COM-9991.second: stand ok + stand refused (no live marks yet!)
        # - COM-9992.sync: two pre-promotion live calls 1h apart, promoted 90m ago -> overdue!
        promo_2_dt = now - timedelta(minutes=90)
        promo_2_ts = iso(promo_2_dt)
        writer.append(
            "delivery/blue-promoted",
            {
                "element_ids": ["COM-9992"],
                "revision": "rev-43",
                "host": "HOST-prod",
            },
            ts=promo_2_ts,
        )

        op_conn = connect_op_store(tmp_path, create=True)
        assert op_conn is not None
        try:

            def insert_op(
                ts: str,
                element_id: str,
                operation: str,
                outcome: str,
                origin: str,
                revision: str,
                run_id: str,
                fingerprint: str,
            ) -> None:
                op_conn.execute(
                    "INSERT INTO op_events ("
                    "ts, element_id, operation, event, level, message, run_id, "
                    "span_id, parent_span_id, outcome, duration_ms, payload, host, signature, origin"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        ts,
                        element_id,
                        operation,
                        "op/finished",
                        "info",
                        f"{element_id}.{operation} {outcome}",
                        run_id,
                        None,
                        None,
                        outcome,
                        1.5,
                        json.dumps(
                            {
                                "build_revision": revision,
                                "code_fingerprint": fingerprint,
                            }
                        ),
                        "HOST-prod",
                        None,
                        origin,
                    ),
                )

            # COM-9991 initial observations: first has live ok + live empty; second only stand marks.
            obs_first_ok_ts = iso(now - timedelta(minutes=50))
            obs_first_empty_ts = iso(now - timedelta(minutes=45))
            insert_op(
                obs_first_ok_ts,
                "COM-9991",
                "first",
                "ok",
                "live",
                "rev-42",
                "run-live-1",
                fp_first,
            )
            insert_op(
                obs_first_empty_ts,
                "COM-9991",
                "first",
                "empty",
                "live",
                "rev-42",
                "run-live-2",
                fp_first,
            )
            insert_op(
                iso(now - timedelta(minutes=40)),
                "COM-9991",
                "second",
                "ok",
                "stand",
                "rev-42",
                "run-stand-1",
                fp_second,
            )
            insert_op(
                iso(now - timedelta(minutes=39)),
                "COM-9991",
                "second",
                "refused",
                "stand",
                "rev-42",
                "run-stand-2",
                fp_second,
            )

            # COM-9992 pre-promotion live calls (3h ago and 2h ago -> 1h median interval)
            # from an earlier build fingerprint before the current code shipped in rev-43.
            insert_op(
                iso(promo_2_dt - timedelta(hours=2)),
                "COM-9992",
                "sync",
                "ok",
                "live",
                "rev-40",
                "run-pre-1",
                "old-fp-rev-40",
            )
            insert_op(
                iso(promo_2_dt - timedelta(hours=1)),
                "COM-9992",
                "sync",
                "ok",
                "live",
                "rev-40",
                "run-pre-2",
                "old-fp-rev-40",
            )
            op_conn.commit()
        finally:
            op_conn.close()

        record_observation_marks(tmp_path, refresh=False)

        # Before COM-9991.second has a live ok mark, COM-9991 is still waiting (stand mark does not count).
        partial_card = load_card(tmp_path, storage, element_id="COM-9991")
        assert partial_card["part_errors"] == {}
        partial_le = partial_card["live_evidence"]
        assert partial_le["verdict"] == "waiting"
        assert partial_le["observed"] is False
        assert partial_le["waiting"] is True
        by_op = {
            entry["name"]: entry["states"] for entry in partial_le["state_coverage"]
        }
        assert by_op["first"]["ok"]["observed"] is True
        assert by_op["first"]["empty"]["observed"] is True
        assert by_op["first"]["refused"]["observed"] is False
        assert by_op["second"]["ok"]["observed"] is False
        assert by_op["second"]["empty"]["observed"] is False
        assert by_op["second"]["refused"]["observed"] is False

        # Now COM-9991.second gets a live ok observation -> confirmed!
        obs_second_ok_ts = iso(now - timedelta(minutes=10))
        op_conn = connect_op_store(tmp_path, create=False)
        assert op_conn is not None
        try:
            op_conn.execute(
                "INSERT INTO op_events ("
                "ts, element_id, operation, event, level, message, run_id, "
                "span_id, parent_span_id, outcome, duration_ms, payload, host, signature, origin"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    obs_second_ok_ts,
                    "COM-9991",
                    "second",
                    "op/finished",
                    "info",
                    "COM-9991.second ok",
                    "run-live-3",
                    None,
                    None,
                    "ok",
                    2.0,
                    json.dumps(
                        {
                            "build_revision": "rev-42",
                            "code_fingerprint": fp_second,
                        }
                    ),
                    "HOST-prod",
                    None,
                    "live",
                ),
            )
            op_conn.commit()
        finally:
            op_conn.close()
        record_observation_marks(tmp_path, refresh=False)

        # E1, E2, E3: confirmed two-operation card.
        card_1 = load_card(tmp_path, storage, element_id="COM-9991")
        assert card_1["part_errors"] == {}
        le_1 = card_1["live_evidence"]
        assert le_1["verdict"] == "confirmed"
        assert le_1["observed"] is True
        assert le_1["waiting"] is False
        assert le_1["overdue"] is False
        assert le_1["signal"] == {
            "kind": "operation",
            "name": "first",
            "operation": "COM-9991.first",
            "operations": ["COM-9991.first", "COM-9991.second"],
            "host": "HOST-prod",
        }
        last_obs = le_1["last_observation"]
        assert last_obs is not None
        assert last_obs["ts"] == obs_second_ok_ts
        assert last_obs["revision"] == "rev-42"
        assert last_obs["run_id"] == "run-live-3"
        assert isinstance(last_obs["event_seq"], int)
        assert last_obs["operation"] == "COM-9991.second"
        assert last_obs["host"] == "HOST-prod"

        cov_1 = {entry["name"]: entry["states"] for entry in le_1["state_coverage"]}
        assert cov_1["first"]["ok"]["observed"] is True
        assert cov_1["first"]["empty"]["observed"] is True
        assert cov_1["first"]["refused"]["observed"] is False
        assert cov_1["second"]["ok"]["observed"] is True
        assert cov_1["second"]["empty"]["observed"] is False
        assert cov_1["second"]["refused"]["observed"] is False

        # E4: overdue tested element waiting for its live signal.
        card_2 = load_card(tmp_path, storage, element_id="COM-9992")
        assert card_2["part_errors"] == {}
        le_2 = card_2["live_evidence"]
        assert le_2["verdict"] == "waiting"
        assert le_2["observed"] is False
        assert le_2["waiting"] is True
        assert le_2["overdue"] is True
        assert le_2["expected_at"] == (promo_2_dt + timedelta(hours=1)).isoformat()
        assert le_2["last_observation"] is None
        assert le_2["signal"] == {
            "kind": "operation",
            "name": "sync",
            "operation": "COM-9992.sync",
            "operations": ["COM-9992.sync"],
            "host": "HOST-prod",
        }
        cov_2 = le_2["state_coverage"][0]["states"]
        assert cov_2["ok"]["observed"] is False
        assert cov_2["empty"]["observed"] is False
        assert cov_2["refused"]["observed"] is False
    finally:
        for addr in ("COM-9991.first", "COM-9991.second", "COM-9992.sync"):
            tracing._operation_registry.pop(addr, None)


@verifies(
    "COM-2722",
    note="with rows lagging, the by-key card equals the whole-projection card.",
)
def test_card_slice_lagging_equals_full(tmp_path: Path, monkeypatch) -> None:
    from src.journal import store
    from src.journal.models import JournalEvent
    from src.journal.projections import cache
    from src.journal.projections.cache import ProjectionCache
    from src.journal.projections.element_versions import ElementVersionsProjection
    from src.mcp import journal_tools

    monkeypatch.setattr(
        ElementVersionsProjection, "count_owner_versions", lambda *a: None
    )
    storage = _make_storage(tmp_path)
    for eid, title, acs in (
        ("E-1", "Planned element", [{"id": "AC-1"}]),
        ("E-2", "Other element", []),
        ("E-3", "Unplanned element", []),
    ):
        storage.write_element(
            Element(
                id=eid,
                aspect="implementation",
                element_type="host",
                title=title,
                status=ElementStatus.CONFIRMED,
                attributes={"acceptance": acs} if acs else {},
            )
        )
    store.append_event(
        tmp_path,
        JournalEvent(
            seq=1,
            ts="2030-01-02T00:00:00Z",
            kind="element/changed",
            elements=["E-1"],
            payload={"project": tmp_path.name, "element_id": "E-1", "action": "update"},
        ),
    )
    states = {
        "delivery_state": {
            "version": 1,
            "elements": {
                "E-1": {"plan_id": "P1"},
                "E-2": {"plan_id": "P2"},
            },
            "plans": {
                "P1": {
                    "status": "in_progress",
                    "wbs": {"T1": [], "T2": []},
                    "task_status": {"T1": "done", "T2": "running"},
                },
                "P2": {
                    "status": "done",
                    "wbs": {"T1": []},
                    "task_status": {"T1": "done"},
                },
            },
        },
        "element_versions": {
            "version": 1,
            "elements": {
                "E-1": {"versions": [{"ts": "2030-01-02T00:00:00Z", "agent": "coder"}]},
                "E-2": {"versions": [{"ts": "2030-01-01T00:00:00Z", "agent": "coder"}]},
            },
        },
        "card_details": {
            "version": 1,
            "elements": {
                "E-1": {
                    "verify": {
                        "ts": "2030-01-02T00:00:00Z",
                        "verdict": "pass",
                        "acceptance_results": [{"ref": "E-1#AC-1", "passed": True}],
                    }
                },
                "E-2": {},
            },
            "plans": {
                "P1": {"T1": {"goal": "First task"}, "T2": {"goal": "Second task"}},
                "P2": {"T1": {"goal": "Other task"}},
            },
            "attempt_ts": {
                "P1::T1": {
                    "1": "2029-01-01T00:00:00Z",
                    "2": "2030-01-02T00:00:00Z",
                },
                "P1::T2": {"1": "2030-01-02T00:00:00Z"},
                "P2::T1": {"1": "2030-01-02T00:00:00Z"},
            },
        },
        "task_records": {
            "version": 1,
            "plan_index": {
                "P1": ["P1::T1", "P1::T2"],
                "P2": ["P2::T1"],
            },
            "task_last_ts": {
                "P1::T1": "2030-01-02T00:00:00Z",
                "P1::T2": "2030-01-02T00:00:00Z",
                "P2::T1": "2030-01-02T00:00:00Z",
            },
            "task_records": {
                "P1::T1": {
                    "attempts": {
                        "1": {
                            "attempt": 1,
                            "role": "coder",
                            "run_id": "R1",
                            "cost_usd": 0.5,
                            "tokens": 100,
                            "element_ids": ["E-1"],
                        },
                        "2": {
                            "attempt": 2,
                            "role": "coder",
                            "run_id": "R2",
                            "cost_usd": 1.25,
                            "tokens": 250,
                            "element_ids": ["E-1"],
                        },
                    }
                },
                "P1::T2": {
                    "attempts": {
                        "1": {
                            "attempt": 1,
                            "role": "verifier",
                            "run_id": "R3",
                            "cost_usd": 2.0,
                            "tokens": 400,
                            "element_ids": ["E-OTHER"],
                        }
                    }
                },
                "P2::T1": {
                    "attempts": {
                        "1": {
                            "attempt": 1,
                            "role": "coder",
                            "run_id": "R4",
                            "cost_usd": 9.0,
                            "tokens": 900,
                        }
                    }
                },
            },
        },
    }
    conn = store.connect(tmp_path, create=False)
    try:
        proj_cache = ProjectionCache(tmp_path)
        for key, state in states.items():
            proj_cache._save_rows(conn, key, state, 1)
        conn.execute("DELETE FROM journal_meta WHERE key = 'card_rows_seq'")
        conn.commit()
    finally:
        conn.close()

    class _Stored:
        def initial(self) -> dict:
            return {"version": 1}

    monkeypatch.setattr(
        journal_tools,
        "get_merged_projections",
        lambda: dict.fromkeys(states, _Stored()),
    )

    def fail_whole(*_a, **_k):
        raise AssertionError("whole projection was loaded on the by-key path")

    with monkeypatch.context() as by_key_ctx:
        by_key_ctx.setattr(journal_tools, "projection_get", fail_whole)
        by_key_e1_all = journal_tools.read_card_slice(
            tmp_path, element_id="E-1", since=""
        )
        by_key_e1_direct = journal_tools.read_card_slice_by_key(
            tmp_path, element_id="E-1", since=""
        )
        by_key_e1_cut = journal_tools.read_card_slice(
            tmp_path, element_id="E-1", since="2030-01-01T00:00:00Z"
        )
        by_key_e3 = journal_tools.read_card_slice(tmp_path, element_id="E-3", since="")
        by_key_card_e1 = journal_tools.load_card(
            tmp_path, storage, element_id="E-1", window="all"
        )
        by_key_card_e3 = journal_tools.load_card(
            tmp_path, storage, element_id="E-3", window="all"
        )

    def fail_rows(*_a, **_k):
        raise AssertionError("projection_rows was read on the whole-projection path")

    with monkeypatch.context() as full_ctx:
        full_ctx.setattr(journal_tools, "_stored_rows_usable", lambda *_a, **_k: False)
        full_ctx.setattr(cache, "read_projection_rows", fail_rows)
        full_ctx.setattr(
            journal_tools,
            "projection_get",
            lambda _path, *, key, committed=True: {"state": states[key]},
        )
        full_e1_all = journal_tools.read_card_slice(
            tmp_path, element_id="E-1", since=""
        )
        full_e1_cut = journal_tools.read_card_slice(
            tmp_path, element_id="E-1", since="2030-01-01T00:00:00Z"
        )
        full_e3 = journal_tools.read_card_slice(tmp_path, element_id="E-3", since="")
        full_card_e1 = journal_tools.load_card(
            tmp_path, storage, element_id="E-1", window="all"
        )
        full_card_e3 = journal_tools.load_card(
            tmp_path, storage, element_id="E-3", window="all"
        )

    assert by_key_e1_all == full_e1_all
    assert by_key_e1_direct == full_e1_all
    assert by_key_e1_cut == full_e1_cut
    assert by_key_e1_cut["costs"] == [1.25]
    assert by_key_e1_cut["tokens"] == [250]
    assert by_key_e3 == full_e3
    assert by_key_card_e1 == full_card_e1
    assert by_key_card_e3 == full_card_e3


@verifies("COM-3063")
def test_convergence_burndown_recount(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import math
    from datetime import UTC, datetime

    from src.mcp import journal_tools

    fixed_now = datetime(2026, 10, 22, 16, 0, tzinfo=UTC)

    class _Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return fixed_now.astimezone(tz) if tz else fixed_now.replace(tzinfo=None)

    monkeypatch.setattr(journal_tools, "datetime", _Clock)

    writer = JournalWriter(tmp_path)

    def _emit_created(
        eid: str,
        ts: str,
        *,
        aspect: str = "sources",
        element_type: str = "source",
        status: str = "reviewed",
        owner_approved: bool | None = True,
        tags: list[str] | None = None,
    ) -> None:
        payload: dict[str, object] = {
            "element_id": eid,
            "action": "created",
            "aspect": aspect,
            "element_type": element_type,
            "status": status,
        }
        if owner_approved is not None:
            payload["owner_approved"] = owner_approved
        if tags is not None:
            payload["tags"] = tags
        writer.append("element/changed", payload, elements=[eid], ts=ts)

    def _emit_closed(
        eid: str,
        ts: str,
        *,
        old_status: str = "reviewed",
        new_status: str = "confirmed",
        aspect: str = "sources",
        element_type: str = "source",
    ) -> None:
        writer.append(
            "status/transition",
            {
                "element_id": eid,
                "old_status": old_status,
                "new_status": new_status,
                "by": "agent:tester",
            },
            elements=[eid],
            ts=ts,
        )
        # Emit the paired element/changed event too to confirm no double-counting.
        writer.append(
            "element/changed",
            {
                "element_id": eid,
                "action": "updated",
                "aspect": aspect,
                "element_type": element_type,
                "status": new_status,
            },
            elements=[eid],
            ts=ts,
        )

    # Pre-window sources that will be closed on 21.10 (42) and 22.10 (86),
    # plus 58 open approved non-backlog sources remaining on 22.10.
    for i in range(42):
        _emit_created(f"SRC-PRE21-{i}", "2026-10-05T10:00:00Z")
    for i in range(86):
        _emit_created(f"SRC-PRE22-{i}", "2026-10-06T10:00:00Z")

    # Excluded from open scope: unapproved drafts and backlog-tagged sources.
    for i in range(4):
        _emit_created(
            f"SRC-UNAPPROVED-{i}",
            "2026-10-07T10:00:00Z",
            status="draft",
            owner_approved=False,
        )
    for i in range(3):
        _emit_created(
            f"SRC-BACKLOG-{i}",
            "2026-10-07T11:00:00Z",
            status="reviewed",
            owner_approved=True,
            tags=["backlog"],
        )

    # 21.10: 40 received (20 approved open + 20 unapproved draft) and 42 closed.
    for i in range(20):
        _emit_created(f"SRC-D21-OPEN-{i}", "2026-10-21T09:00:00Z", status="reviewed")
    for i in range(20):
        _emit_created(
            f"SRC-D21-UNAPP-{i}",
            "2026-10-21T10:00:00Z",
            status="draft",
            owner_approved=False,
        )
    for i in range(42):
        _emit_closed(f"SRC-PRE21-{i}", "2026-10-21T15:00:00Z", new_status="confirmed")

    # 22.10: 75 received (38 approved open + 37 unapproved/backlog => 20 + 38 = 58 open)
    # and 86 closed (80 confirmed + 6 deprecated).
    for i in range(38):
        _emit_created(f"SRC-D22-OPEN-{i}", "2026-10-22T09:00:00Z", status="reviewed")
    for i in range(37):
        _emit_created(
            f"SRC-D22-BACKLOG-{i}",
            "2026-10-22T10:00:00Z",
            status="reviewed",
            owner_approved=True,
            tags=["backlog"],
        )
    for i in range(80):
        _emit_closed(f"SRC-PRE22-{i}", "2026-10-22T14:00:00Z", new_status="confirmed")
    for i in range(80, 86):
        _emit_closed(f"SRC-PRE22-{i}", "2026-10-22T15:00:00Z", new_status="deprecated")

    # Non-source elements on 22.10: 5 created, 2 closed => 3 open elements.
    for i in range(5):
        _emit_created(
            f"REQ-D22-{i}",
            "2026-10-22T11:00:00Z",
            aspect="requirements",
            element_type="requirement",
            status="reviewed",
            owner_approved=None,
        )
    for i in range(2):
        _emit_closed(
            f"REQ-D22-{i}",
            "2026-10-22T13:00:00Z",
            aspect="requirements",
            element_type="requirement",
            new_status="confirmed",
        )

    src_report = journal_tools.compute_convergence_burndown(tmp_path)
    assert src_report["unit"] == "sources"
    assert src_report["days"] == 14
    assert src_report["as_of"] == "2026-10-22"
    assert src_report["open_scope"] == 58
    assert len(src_report["series"]) == 14
    assert src_report["series"][0]["date"] == "2026-10-09"
    assert src_report["series"][-1]["date"] == "2026-10-22"

    by_date = {p["date"]: p for p in src_report["series"]}
    d21 = by_date["2026-10-21"]
    assert d21["received"] == 40
    assert d21["closed"] == 42
    assert d21["confirmed"] == 42
    assert d21["deprecated"] == 0
    assert d21["convergence"] == 2
    assert d21["remaining_scope"] == 69

    d22 = by_date["2026-10-22"]
    assert d22["received"] == 75
    assert d22["closed"] == 86
    assert d22["confirmed"] == 80
    assert d22["deprecated"] == 6
    assert d22["convergence"] == 11
    assert d22["remaining_scope"] == 58
    assert src_report["today"] == d22

    expected_avg_7d = round((2 + 11) / 7, 2)
    expected_avg_3d = round((0 + 2 + 11) / 3, 2)
    assert src_report["avg_convergence"] == expected_avg_7d
    assert src_report["trend"]["avg_7d"] == expected_avg_7d
    assert src_report["trend"]["avg_3d"] == expected_avg_3d
    assert src_report["trend"]["direction"] == "improving"

    proj = src_report["projection"]
    assert proj["converging"] is True
    assert proj["days_to_zero"] == math.ceil(58 / (13 / 7))
    assert proj["projected_zero_date"] is not None
    assert len(proj["points"]) == 14
    assert proj["points"][0]["remaining_scope"] < 58

    # Second unit: elements (includes both sources and non-source elements).
    el_report = journal_tools.compute_convergence_burndown(tmp_path, unit="elements")
    assert el_report["unit"] == "elements"
    assert el_report["open_scope"] == 61
    el_d22 = {p["date"]: p for p in el_report["series"]}["2026-10-22"]
    assert el_d22["received"] == 80
    assert el_d22["closed"] == 88
    assert el_d22["convergence"] == 8

    # Exposed through delivery_board for both units.
    board = journal_tools.delivery_board(tmp_path, window="24h")
    assert "convergence_burndown" in board
    assert board["convergence_burndown"]["sources"]["open_scope"] == 58
    assert board["convergence_burndown"]["elements"]["open_scope"] == 61

    with pytest.raises(ValueError):
        journal_tools.compute_convergence_burndown(tmp_path, unit="invalid")
    with pytest.raises(ValueError):
        journal_tools.compute_convergence_burndown(tmp_path, days=0)


@verifies("COM-3047")
def test_card_header_fields_confirmed_source_open_markers_for_open_element(
    tmp_path: Path, monkeypatch
) -> None:
    """Open derived elements expose one deduplicated marker per confirmed source
    without filing new sources or scanning all elements.
    """
    from src.mcp import journal_tools

    storage = _make_storage(tmp_path)
    storage.write_element(
        Element(
            id="SRC-001",
            aspect="sources",
            element_type="source",
            title="Confirmed Source",
            status=ElementStatus.CONFIRMED,
        )
    )
    storage.write_element(
        Element(
            id="SRC-002",
            aspect="sources",
            element_type="source",
            title="Open Source",
            status=ElementStatus.REVIEWED,
        )
    )
    storage.write_element(
        Element(
            id="HOST-001",
            aspect="implementation",
            element_type="host",
            title="Open Host",
            status=ElementStatus.TESTED,
            derived_from=["SRC-001", "SRC-001", "SRC-002"],
        )
    )
    storage.write_element(
        Element(
            id="HOST-002",
            aspect="implementation",
            element_type="host",
            title="Confirmed Host",
            status=ElementStatus.CONFIRMED,
            derived_from=["SRC-001"],
        )
    )

    host_open = storage.read_element("HOST-001")
    host_confirmed = storage.read_element("HOST-002")

    def no_scan(*_a, **_k):
        raise AssertionError("listed all elements")

    def no_write(*_a, **_k):
        raise AssertionError("wrote an element")

    monkeypatch.setattr(storage, "list_all", no_scan)
    monkeypatch.setattr(storage, "write_element", no_write)

    header_open = journal_tools._card_header_fields(
        tmp_path, storage, host_open, versions=[]
    )
    assert header_open["confirmed_source_open_markers"] == [
        {
            "marker": "confirmed_source_open_elements",
            "element_id": "HOST-001",
            "source_id": "SRC-001",
            "element_status": "tested",
        }
    ]

    header_confirmed = journal_tools._card_header_fields(
        tmp_path, storage, host_confirmed, versions=[]
    )
    assert header_confirmed["confirmed_source_open_markers"] == []

    view = journal_tools.element_view(tmp_path, storage, element_id="HOST-001")
    assert view["confirmed_source_open_markers"] == [
        {
            "marker": "confirmed_source_open_elements",
            "element_id": "HOST-001",
            "source_id": "SRC-001",
            "element_status": "tested",
        }
    ]


@verifies("COM-3047")
def test_card_header_fields_confirmed_source_open_markers_for_source_card(
    tmp_path: Path, monkeypatch
) -> None:
    """Confirmed source cards expose deduplicated markers from indexed journal
    events, drop stale closed elements, and never scan all elements or file sources.
    """
    from src.mcp import journal_tools

    storage = _make_storage(tmp_path)
    storage.write_element(
        Element(
            id="SRC-001",
            aspect="sources",
            element_type="source",
            title="Confirmed Source",
            status=ElementStatus.CONFIRMED,
        )
    )
    storage.write_element(
        Element(
            id="SRC-002",
            aspect="sources",
            element_type="source",
            title="Open Source",
            status=ElementStatus.REVIEWED,
        )
    )
    storage.write_element(
        Element(
            id="HOST-001",
            aspect="implementation",
            element_type="host",
            title="Open Host",
            status=ElementStatus.TESTED,
            derived_from=["SRC-001", "SRC-002"],
        )
    )
    storage.write_element(
        Element(
            id="HOST-002",
            aspect="implementation",
            element_type="host",
            title="Confirmed Host",
            status=ElementStatus.CONFIRMED,
            derived_from=["SRC-001"],
        )
    )
    storage.write_element(
        Element(
            id="HOST-003",
            aspect="implementation",
            element_type="host",
            title="Deprecated Host",
            status=ElementStatus.DEPRECATED,
            derived_from=["SRC-001"],
        )
    )

    writer = JournalWriter(tmp_path)
    for _ in range(2):
        writer.append(
            "delivery/confirmed-source-open-marker",
            {
                "marker": "confirmed_source_open_elements",
                "element_id": "HOST-001",
                "source_id": "SRC-001",
                "element_status": "tested",
            },
            elements=["HOST-001", "SRC-001"],
        )
    for stale_id, stale_status in (
        ("HOST-002", "confirmed"),
        ("HOST-003", "deprecated"),
    ):
        writer.append(
            "delivery/confirmed-source-open-marker",
            {
                "marker": "confirmed_source_open_elements",
                "element_id": stale_id,
                "source_id": "SRC-001",
                "element_status": stale_status,
            },
            elements=[stale_id, "SRC-001"],
        )
    writer.append(
        "delivery/confirmed-source-open-marker",
        {
            "marker": "confirmed_source_open_elements",
            "element_id": "HOST-001",
            "source_id": "SRC-002",
            "element_status": "tested",
        },
        elements=["HOST-001", "SRC-002"],
    )

    src_confirmed = storage.read_element("SRC-001")
    src_open = storage.read_element("SRC-002")

    def no_scan(*_a, **_k):
        raise AssertionError("listed all elements")

    def no_write(*_a, **_k):
        raise AssertionError("wrote an element")

    monkeypatch.setattr(storage, "list_all", no_scan)
    monkeypatch.setattr(storage, "write_element", no_write)

    header_confirmed = journal_tools._card_header_fields(
        tmp_path, storage, src_confirmed, versions=[]
    )
    assert header_confirmed["confirmed_source_open_markers"] == [
        {
            "marker": "confirmed_source_open_elements",
            "element_id": "HOST-001",
            "source_id": "SRC-001",
            "element_status": "tested",
        }
    ]
    assert header_confirmed["titles"]["HOST-001"] == "Open Host"

    header_open_source = journal_tools._card_header_fields(
        tmp_path, storage, src_open, versions=[]
    )
    assert header_open_source["confirmed_source_open_markers"] == []


@verifies("COM-3094")
def test_inbox_incoming_stream_one_door(tmp_path: Path) -> None:
    """inbox() exposes Decisions and Incoming streams with own counters from
    the single sources queue before analysis (one-door rule)."""
    from src.agents.questions import QuestionList
    from src.mcp.journal_tools import inbox
    from src.storage.filesystem import shared_storage

    storage = _make_storage(tmp_path)
    # Seed one owner decision so the Decisions counter is independent.
    ql = QuestionList(tmp_path)
    ql.ask(
        agent="analyst",
        question="Approve schema change for SRC-101?",
        source="SRC-101",
        audience="owner",
        options=["approve", "reject"],
    )

    # Seed raw signals across channels directly in the sources aspect (one door).
    storage.write_element(
        Element(
            aspect="sources",
            element_type="source",
            id="SRC-101",
            title="Invoice PDF fails to export",
            status=ElementStatus.DRAFT,
            attributes={
                "channel": "email",
                "sender": "customer@example.com",
                "time": "2026-10-14T10:05:00Z",
                "short_text": "Invoice PDF fails to export",
                "attachments": [
                    {
                        "name": "trace.pdf",
                        "url": "/files/trace.pdf",
                        "content_type": "application/pdf",
                    }
                ],
            },
        )
    )
    storage.write_element(
        Element(
            aspect="sources",
            element_type="source",
            id="SRC-102",
            title="Checkout timeout spike",
            status=ElementStatus.DRAFT,
            attributes={
                "channel": "slack",
                "sender": "@alice",
                "time": "2026-10-14T10:04:00Z",
                "attachments": ["stack.log"],
                "incoming_state": "in_analysis",
            },
        )
    )
    storage.write_element(
        Element(
            aspect="sources",
            element_type="source",
            id="SRC-103",
            title="Updated tax calculation rules",
            status=ElementStatus.REVIEWED,
            attributes={
                "channel": "document",
                "sender": "pm",
                "time": "2026-10-14T09:50:00Z",
            },
        )
    )
    storage.write_element(
        Element(
            aspect="implementation",
            element_type="code_artifact",
            id="CODE-103",
            title="Tax calculator",
            status=ElementStatus.REVIEWED,
            derived_from=["SRC-103"],
        )
    )
    storage.write_element(
        Element(
            aspect="sources",
            element_type="source",
            id="SRC-104",
            title="Already tracked screen remark",
            status=ElementStatus.DEPRECATED,
            attributes={
                "channel": "screen",
                "sender": "owner",
                "time": "2026-10-14T09:40:00Z",
                "merged_into": "SRC-101",
            },
        )
    )
    storage.write_element(
        Element(
            aspect="sources",
            element_type="source",
            id="SRC-105",
            title="Staging probe noise",
            status=ElementStatus.DEPRECATED,
            attributes={
                "channel": "log_detector",
                "sender": "detector",
                "time": "2026-10-14T09:30:00Z",
                "decline_reason": "Transient staging probe noise",
            },
        )
    )

    feed = inbox(tmp_path)
    assert feed["open_count_owner"] == 1
    assert len(feed["questions"]) == 1
    assert feed["incoming_count"] == 1

    by_id = {row["id"]: row for row in feed["incoming"]}
    assert set(by_id) == {"SRC-101", "SRC-102", "SRC-103", "SRC-104", "SRC-105"}

    assert by_id["SRC-101"]["channel"] == "email"
    assert by_id["SRC-101"]["sender"] == "customer@example.com"
    assert by_id["SRC-101"]["time"] == "2026-10-14T10:05:00Z"
    assert by_id["SRC-101"]["short_text"] == "Invoice PDF fails to export"
    assert by_id["SRC-101"]["attachments"] == [
        {
            "name": "trace.pdf",
            "url": "/files/trace.pdf",
            "content_type": "application/pdf",
        }
    ]
    assert by_id["SRC-101"]["state"] == "new"

    assert by_id["SRC-102"]["state"] == "in_analysis"
    assert by_id["SRC-102"]["attachments"] == [{"name": "stack.log"}]

    assert by_id["SRC-103"]["state"] == "turned_into_changes"
    assert by_id["SRC-103"]["changed_elements"] == ["CODE-103"]

    assert by_id["SRC-104"]["state"] == "merged"
    assert by_id["SRC-104"]["merged_into"] == "SRC-101"

    assert by_id["SRC-105"]["state"] == "declined"
    assert by_id["SRC-105"]["decline_reason"] == "Transient staging probe noise"

    # One-door rule: adding a draft source directly to storage immediately
    # appears in inbox().incoming without any second queue.
    shared_storage(tmp_path).write_element(
        Element(
            aspect="sources",
            element_type="source",
            id="SRC-106",
            title="Tracker bug from Jira",
            status=ElementStatus.DRAFT,
            attributes={
                "channel": "jira",
                "sender": "bob",
                "time": "2026-10-14T10:10:00Z",
            },
        )
    )
    updated = inbox(tmp_path)
    assert updated["incoming_count"] == 2
    assert any(
        r["id"] == "SRC-106" and r["channel"] == "jira" and r["state"] == "new"
        for r in updated["incoming"]
    )


@verifies("COM-3095")
def test_incoming_signal_triage_and_relation_hint(tmp_path: Path) -> None:
    """triage_incoming_signal handles accept, merge, decline, and ask_sender
    via the same channel; suggest_related_sources produces the 'looks like
    SRC-…' hint from model relations."""
    from src.mcp.journal_tools import (
        inbox,
        suggest_related_sources,
        triage_incoming_signal,
    )
    from src.storage.models import RelationshipEntry

    storage = _make_storage(tmp_path)
    storage.write_element(
        Element(
            aspect="implementation",
            element_type="code_artifact",
            id="CODE-99",
            title="Billing exporter",
            status=ElementStatus.REVIEWED,
        )
    )
    # Existing open source linked to CODE-99 (different wording from SRC-201).
    storage.write_element(
        Element(
            aspect="sources",
            element_type="source",
            id="SRC-200",
            title="Quarterly ledger pipeline",
            status=ElementStatus.REVIEWED,
            relationships={
                "violates": [RelationshipEntry(target="CODE-99", role="violates")]
            },
            attributes={"channel": "jira", "sender": "ops"},
        )
    )
    # New signal with zero text overlap with SRC-200, but shares model relation CODE-99.
    storage.write_element(
        Element(
            aspect="sources",
            element_type="source",
            id="SRC-201",
            title="Broken download button",
            status=ElementStatus.DRAFT,
            relationships={
                "violates": [RelationshipEntry(target="CODE-99", role="violates")]
            },
            attributes={
                "channel": "slack",
                "sender": "@alice",
                "time": "2026-10-14T11:00:00Z",
            },
        )
    )
    storage.write_element(
        Element(
            aspect="sources",
            element_type="source",
            id="SRC-202",
            title="Duplicate billing report",
            status=ElementStatus.DRAFT,
            relationships={
                "violates": [RelationshipEntry(target="CODE-99", role="violates")]
            },
            attributes={
                "channel": "jira",
                "sender": "bob",
                "time": "2026-10-14T11:01:00Z",
            },
        )
    )
    storage.write_element(
        Element(
            aspect="sources",
            element_type="source",
            id="SRC-203",
            title="Transient probe alert",
            status=ElementStatus.DRAFT,
            attributes={
                "channel": "log_detector",
                "sender": "detector",
                "time": "2026-10-14T11:02:00Z",
            },
        )
    )
    storage.write_element(
        Element(
            aspect="sources",
            element_type="source",
            id="SRC-204",
            title="PDF attachment missing",
            status=ElementStatus.DRAFT,
            attributes={
                "channel": "email",
                "sender": "customer@example.com",
                "subject": "Export broken",
                "message_id": "<orig-204@example.com>",
                "time": "2026-10-14T11:03:00Z",
            },
        )
    )

    # Configure e-mail channel with local outbox_dir for same-channel ask_sender verification.
    outbox_dir = tmp_path / "email_outbox"
    (tmp_path / "local.yaml").write_text(
        yaml.safe_dump(
            {
                "channels": [
                    {
                        "type": "email",
                        "kind": "chat",
                        "enabled": True,
                        "config": {
                            "project_address": "inbox@spec.example",
                            "from_address": "inbox@spec.example",
                            "outbox_dir": str(outbox_dir),
                        },
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    # 1. Model-relation duplicate hint ('looks like SRC-200') without text overlap.
    hint = suggest_related_sources(tmp_path, "SRC-201")
    assert hint["looks_like"] == "SRC-200"
    assert hint["hint"] == "looks like SRC-200"
    assert "SRC-200" in hint["related_sources"]
    top = next(s for s in hint["suggestions"] if s["source_id"] == "SRC-200")
    assert "model_relations" in top["reasons"]
    assert "CODE-99" in top["shared_elements"]

    before = inbox(tmp_path)
    assert before["incoming_count"] == 4
    row_201 = next(r for r in before["incoming"] if r["id"] == "SRC-201")
    assert row_201["looks_like"] == "SRC-200"

    # 2. Accept: new -> in_analysis
    res_accept = triage_incoming_signal(tmp_path, "SRC-201", "accept")
    assert res_accept["status"] == "ok"
    assert res_accept["state"] == "in_analysis"

    # 3. Merge into open source SRC-200
    res_merge = triage_incoming_signal(
        tmp_path, "SRC-202", "merge", target_source_id="SRC-200"
    )
    assert res_merge["status"] == "ok"
    assert res_merge["state"] == "merged"
    assert res_merge["merged_into"] == "SRC-200"
    merged_target = storage.read_element("SRC-200")
    assert merged_target is not None
    assert "SRC-202" in merged_target.attributes.get("incoming_triage", {}).get(
        "merged_signals", []
    )

    # 4. Decline with reason
    res_decline = triage_incoming_signal(
        tmp_path, "SRC-203", "decline", reason="Duplicate staging alert"
    )
    assert res_decline["status"] == "ok"
    assert res_decline["state"] == "declined"
    assert res_decline["decline_reason"] == "Duplicate staging alert"

    # 5. Ask sender via the same channel (email)
    res_ask = triage_incoming_signal(
        tmp_path,
        "SRC-204",
        "ask_sender",
        question="Which invoice ID failed to export?",
    )
    assert res_ask["status"] == "ok"
    assert res_ask["channel"] == "email"
    assert res_ask["sender"] == "customer@example.com"
    assert res_ask["sent"] is True
    assert res_ask["state"] == "new"

    sent_files = list(outbox_dir.glob("*.eml"))
    assert len(sent_files) == 1
    raw_reply = sent_files[0].read_text(encoding="utf-8")
    assert "To: customer@example.com" in raw_reply
    assert "In-Reply-To: <orig-204@example.com>" in raw_reply
    assert "X-Spec-Editor-Signal: SRC-204" in raw_reply
    assert "Which invoice ID failed to export?" in raw_reply

    # Feed reflects all updated states and remaining active count (only SRC-204 is still 'new').
    after = inbox(tmp_path)
    assert after["incoming_count"] == 1
    after_by_id = {r["id"]: r for r in after["incoming"]}
    assert after_by_id["SRC-201"]["state"] == "in_analysis"
    assert after_by_id["SRC-202"]["state"] == "merged"
    assert after_by_id["SRC-202"]["merged_into"] == "SRC-200"
    assert after_by_id["SRC-203"]["state"] == "declined"
    assert after_by_id["SRC-203"]["decline_reason"] == "Duplicate staging alert"
    assert after_by_id["SRC-204"]["state"] == "new"


@verifies(
    "COM-3263",
    note="stand state, deploy failing, parked elements, serialisation points and waiting badges use cached_events and cached_by_seq instead of uncached journal scans.",
)
def test_delivery_board_uses_cached_events_not_journal_scan(
    tmp_path: Path, monkeypatch
) -> None:
    """Board sub-folds read through ``cached_events`` and memoize via
    ``cached_by_seq``: cold calls consult the shared hot-window store and
    repeat calls at the same journal sequence read zero journal events."""
    from datetime import UTC, datetime

    from src.extensions import symbols as ext_symbols
    from src.journal import seq_cache
    from src.mcp import journal_tools
    from tests.needs_plugin import plugin_or_skip

    parked_elements = plugin_or_skip("delivery.element_parking", "parked_elements")

    seq_cache.invalidate(tmp_path)
    try:
        writer = JournalWriter(tmp_path)
        writer.append(
            "element/parked",
            payload={"element_id": "EL-1", "by": "human", "reason": "hold"},
        )
        writer.append(
            "element/parked",
            payload={"element_id": "EL-2", "by": "human", "reason": "gate"},
        )
        writer.append("element/unparked", payload={"element_id": "EL-1"})
        writer.append("delivery/green-stand-deployed", payload={"rev": "abc123"})
        writer.append("delivery/plan-closed", payload={"status": "done"})
        writer.append(
            "delivery/deploy-incident-opened",
            payload={"incident_id": "INC-1", "error": "boom", "plan_ids": ["P-1"]},
        )

        kinds_seen: list[tuple[str, ...]] = []
        real_cached_events = seq_cache.cached_events

        def spy_cached(project_path, kinds, **kw):
            kinds_seen.append(tuple(kinds))
            return real_cached_events(project_path, kinds, **kw)

        monkeypatch.setattr(seq_cache, "cached_events", spy_cached)
        monkeypatch.setattr(journal_tools, "cached_events", spy_cached)
        reads = _spy_journal_reads(monkeypatch)

        # 1. parked_elements: cold call uses cached_events, repeats hit cached_by_seq.
        first_parked = parked_elements(tmp_path)
        assert set(first_parked) == {"EL-2"}
        assert first_parked["EL-2"]["reason"] == "gate"
        assert kinds_seen == [("element/parked", "element/unparked")]
        assert reads, "the cold fold went through the event store's read"

        reads.clear()
        kinds_seen.clear()
        for _ in range(3):
            assert parked_elements(tmp_path) == first_parked
        assert reads == []
        assert kinds_seen == []

        # 2. _stand_state: cold call uses cached_events, repeats hit cached_by_seq.
        first_stand = journal_tools._stand_state(tmp_path)
        assert first_stand["last_deploy_at"] is not None
        assert first_stand["last_closure_at"] is not None
        assert first_stand["deploy_broken_since"] is not None
        assert len(kinds_seen) == 1
        assert "delivery/green-stand-deployed" in kinds_seen[0]

        reads.clear()
        kinds_seen.clear()
        for _ in range(3):
            assert journal_tools._stand_state(tmp_path) == first_stand
        assert reads == []
        assert kinds_seen == []

        # 3. _deploy_failing: cold call uses cached_events, repeats hit cached_by_seq.
        first_failing = journal_tools._deploy_failing(tmp_path)
        assert first_failing is not None
        assert first_failing["signature"] == "boom"
        assert first_failing["plans_waiting"] == 1
        assert len(kinds_seen) == 1
        assert "delivery/deploy-incident-opened" in kinds_seen[0]

        reads.clear()
        kinds_seen.clear()
        for _ in range(3):
            assert journal_tools._deploy_failing(tmp_path) == first_failing
        assert reads == []
        assert kinds_seen == []

        # 4. _serialisation_points: memoized via cached_by_seq across repeats.
        serial_calls = 0

        def fake_serial_report(_project_path, *, storage=None, scope=None):
            nonlocal serial_calls
            serial_calls += 1
            return [{"element": "EL-2", "queued_plans": ["P-1"]}]

        monkeypatch.setattr(journal_tools, "_serialisation_report", fake_serial_report)
        first_serial = journal_tools._serialisation_points(tmp_path)
        assert first_serial == [{"element": "EL-2", "queued_plans": ["P-1"]}]
        for _ in range(3):
            assert journal_tools._serialisation_points(tmp_path) == first_serial
        assert serial_calls == 1

        # 5. _add_waiting_badges: memoized via cached_by_seq across repeats.
        badge_calls = 0

        def fake_card_badges(_project_path, cards, _now, *, storage=None):
            nonlocal badge_calls
            badge_calls += 1
            return {c["id"]: {"reason": "slot", "blocker": None} for c in cards}

        real_plugin_symbol = ext_symbols.plugin_symbol

        def fake_plugin_symbol(module, name):
            if module == "delivery.board_card_facts" and name == "card_waiting_badges":
                return fake_card_badges
            return real_plugin_symbol(module, name)

        monkeypatch.setattr(ext_symbols, "plugin_symbol", fake_plugin_symbol)
        now = datetime.now(UTC)
        for _ in range(3):
            lanes = [
                {
                    "lane": "coding",
                    "rows": [
                        {
                            "element": "EL-2",
                            "plan": "P-1",
                            "where_now": {"state": "waiting", "position": 1},
                        }
                    ],
                }
            ]
            journal_tools._add_waiting_badges(tmp_path, lanes, {}, now)
            assert lanes[0]["rows"][0]["waiting"] == {
                "reason": "slot",
                "blocker": None,
            }
        assert badge_calls == 1
    finally:
        seq_cache.invalidate(tmp_path)


@verifies(
    "COM-3263",
    note="delivery_board reads committed delivery_state without waiting on a held writer lock and stays within the REQ-099 2 s budget.",
)
def test_delivery_board_no_writer_lock_wait(tmp_path: Path, monkeypatch) -> None:
    """With a writer holding the delivery_state projection key lock, writer
    gate, and an open SQLite write transaction, ``delivery_board`` reads the
    last committed snapshot without waiting and answers within 2 s."""
    import copy
    import threading
    import time
    from concurrent.futures import ThreadPoolExecutor
    from datetime import UTC, datetime

    from src.journal import projections, seq_cache, store
    from src.journal.models import JournalEvent
    from src.journal.projections import Projection, cache
    from src.mcp import journal_tools

    now = datetime.now(UTC).isoformat()

    class _DeliveryStateProjection(Projection):
        key = "delivery_state"

        def initial(self) -> dict:
            return {"elements": {}, "plans": {}, "last_seq": 0}

        def apply(self, state: dict, event: JournalEvent) -> dict:
            state["last_seq"] = event.seq
            return state

    registered = dict(projections.get_merged_projections())
    proj = registered.get("delivery_state") or _DeliveryStateProjection()
    registered["delivery_state"] = proj
    monkeypatch.setattr(projections, "get_merged_projections", lambda: registered)
    monkeypatch.setattr(journal_tools, "get_merged_projections", lambda: registered)

    committed_state = dict(proj.initial())
    committed_state.update(
        {
            "elements": {
                "REQ-COMMITTED": {
                    "phase": "in_progress",
                    "kind": "requirement",
                    "status": "draft",
                    "plan_id": "P-1",
                    "escalation": "none",
                    "question_id": None,
                    "blocked_reason": None,
                    "last_event_ts": now,
                    "gates": {},
                }
            },
            "plans": {
                "P-1": {
                    "status": "in_progress",
                    "last_event_ts": now,
                    "deploy": None,
                }
            },
            "last_seq": 1,
        }
    )

    seq_cache.invalidate(tmp_path)
    cache.ProjectionCache(tmp_path)._save(proj, committed_state, 1)
    conn = store.connect(tmp_path)
    try:
        ev = JournalEvent(seq=1, ts=now, kind="plan/applied", payload={})
        conn.execute(
            "INSERT OR REPLACE INTO journal_events VALUES (1, ?, ?)",
            (now, ev.model_dump_json()),
        )
        conn.commit()
    finally:
        conn.close()

    dirty_state = copy.deepcopy(committed_state)
    dirty_state["elements"]["REQ-UNCOMMITTED"] = dict(
        committed_state["elements"]["REQ-COMMITTED"]
    )
    live_key = (str(tmp_path.resolve()), "delivery_state")
    monkeypatch.setitem(cache._LIVE, live_key, (dirty_state, 2))

    locked = threading.Event()
    release = threading.Event()
    errors: list[BaseException] = []

    def writer() -> None:
        try:
            with (
                cache._projection_writer(tmp_path),
                cache._key_lock(live_key),
            ):
                locked.set()
                # Simulate concurrent journal writes while the projection
                # writer holds both the writer gate and the delivery_state
                # key lock.
                jw = JournalWriter(tmp_path)
                for i in range(5):
                    if release.is_set():
                        break
                    jw.append("plan/heartbeat", payload={"tick": i})
                    release.wait(timeout=0.05)
                release.wait(timeout=10)
        except BaseException as exc:
            errors.append(exc)
            locked.set()

    worker = threading.Thread(target=writer)
    worker.start()
    try:
        assert locked.wait(2), "writer did not acquire locks"
        assert not errors

        def read_board():
            started = time.monotonic()
            board = journal_tools.delivery_board(tmp_path, window="24h")
            return board, time.monotonic() - started

        with ThreadPoolExecutor(1) as readers:
            board, elapsed = readers.submit(read_board).result(timeout=2)

        assert elapsed < 2.0, (
            f"delivery_board exceeded REQ-099 2 s budget: {elapsed:.3f}s"
        )
        assert worker.is_alive(), (
            "delivery_board must finish while the writer still holds its lock"
        )
        assert board["available"] is True
        returned_elements = {
            row["element"] for lane in board["lanes"] for row in lane["rows"]
        }
        assert "REQ-COMMITTED" in returned_elements
        assert "REQ-UNCOMMITTED" not in returned_elements
    finally:
        release.set()
        worker.join(timeout=5)
        seq_cache.invalidate(tmp_path)


@verifies("COM-463")
def test_journal_query_element_filter_bounded_by_limit_and_order(
    tmp_path: Path, monkeypatch
) -> None:
    """Element-filtered journal_query bounds events_by_seqs chunks by limit, order, and min_seq."""
    _make_storage(tmp_path)
    writer = JournalWriter(tmp_path)

    element_seqs: list[int] = []
    rare_seqs: list[int] = []
    for idx in range(25):
        kind = "task/done" if idx in (2, 10, 18, 22) else "element/changed"
        event = writer.append(
            kind,
            {"index": idx},
            run_id="R1",
            agent="tester" if kind == "task/done" else "coding",
            elements=["SRC-BUG-463"],
        )
        element_seqs.append(event.seq)
        if kind == "task/done":
            rare_seqs.append(event.seq)
        if idx % 5 == 0:
            writer.append(
                "element/changed",
                {"other": idx},
                run_id="R1",
                agent="coding",
                elements=["OTHER-001"],
            )

    handler = MCPHandler(project_path=tmp_path, writable=False)

    from src.journal.reader import JournalReader

    fetched_chunks: list[list[int]] = []
    iter_calls: list[tuple] = []
    original_events_by_seqs = JournalReader.events_by_seqs
    original_iter_events = JournalReader.iter_events

    target_root = tmp_path.resolve()

    def _spy_events_by_seqs(self, seqs):
        chunk = list(seqs)
        if Path(self._project_path).resolve() == target_root:
            fetched_chunks.append(chunk)
        return original_events_by_seqs(self, chunk)

    def _spy_iter_events(self, *args, **kwargs):
        if Path(self._project_path).resolve() == target_root:
            iter_calls.append((args, kwargs))
        return original_iter_events(self, *args, **kwargs)

    monkeypatch.setattr(JournalReader, "events_by_seqs", _spy_events_by_seqs)
    monkeypatch.setattr(JournalReader, "iter_events", _spy_iter_events)

    # 1. Descending order (default) with limit=3: fetches only limit+1 newest seqs.
    data_desc = _call(
        handler,
        "journal_query",
        {
            "project_path": str(tmp_path),
            "element": "SRC-BUG-463",
            "limit": 3,
            "order": "desc",
        },
    )
    assert data_desc["count"] == 3
    assert data_desc["truncated"] is True
    assert [e["seq"] for e in data_desc["events"]] == list(reversed(element_seqs[-3:]))
    assert fetched_chunks == [list(reversed(element_seqs[-4:]))]
    assert iter_calls == []

    # 2. Ascending order with min_seq and limit=3: discards seqs < min_seq first,
    #    then fetches only limit+1 oldest remaining seqs.
    fetched_chunks.clear()
    min_seq = element_seqs[10]
    data_asc = _call(
        handler,
        "journal_query",
        {
            "project_path": str(tmp_path),
            "element": "SRC-BUG-463",
            "min_seq": min_seq,
            "limit": 3,
            "order": "asc",
        },
    )
    assert data_asc["count"] == 3
    assert data_asc["truncated"] is True
    assert [e["seq"] for e in data_asc["events"]] == element_seqs[10:13]
    assert fetched_chunks == [element_seqs[10:14]]
    assert all(seq >= min_seq for chunk in fetched_chunks for seq in chunk)
    assert iter_calls == []

    # 3. Secondary kind filter: expands chunks newest-first and stops once
    #    limit+1 matches are found without reading all element events.
    fetched_chunks.clear()
    data_filtered = _call(
        handler,
        "journal_query",
        {
            "project_path": str(tmp_path),
            "element": "SRC-BUG-463",
            "kinds": ["task/done"],
            "limit": 2,
            "order": "desc",
        },
    )
    assert data_filtered["count"] == 2
    assert data_filtered["truncated"] is True
    assert [e["seq"] for e in data_filtered["events"]] == list(reversed(rare_seqs[-2:]))
    total_fetched = sum(len(chunk) for chunk in fetched_chunks)
    assert len(fetched_chunks) >= 2
    assert total_fetched < len(element_seqs)
    assert element_seqs[0] not in {seq for chunk in fetched_chunks for seq in chunk}

    # 4. Non-truncated boundary near tail with min_seq.
    fetched_chunks.clear()
    tail_min_seq = element_seqs[-2]
    data_tail = _call(
        handler,
        "journal_query",
        {
            "project_path": str(tmp_path),
            "element": "SRC-BUG-463",
            "min_seq": tail_min_seq,
            "limit": 5,
            "order": "desc",
        },
    )
    assert data_tail["count"] == 2
    assert data_tail["truncated"] is False
    assert [e["seq"] for e in data_tail["events"]] == list(reversed(element_seqs[-2:]))
    assert fetched_chunks == [list(reversed(element_seqs[-2:]))]

    # 5. min_seq past all element seqs skips events_by_seqs entirely.
    fetched_chunks.clear()
    data_empty = _call(
        handler,
        "journal_query",
        {
            "project_path": str(tmp_path),
            "element": "SRC-BUG-463",
            "min_seq": element_seqs[-1] + 10,
            "limit": 3,
            "order": "asc",
        },
    )
    assert data_empty["count"] == 0
    assert data_empty["truncated"] is False
    assert data_empty["events"] == []
    assert fetched_chunks == []
