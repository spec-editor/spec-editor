"""Tests for the journal-backed MCP tools: journal_query, projection_get,
list_environments (src/mcp/journal_tools.py, wired into src/mcp/server.py).
"""

from __future__ import annotations

import json
from pathlib import Path

from src.journal.writer import JournalWriter
from src.mcp.server import MCPHandler
from src.storage.filesystem import FilesystemStorage
from src.storage.models import Element, ElementStatus, RelationshipEntry

# ======================================================================
# Helpers
# ======================================================================


def _make_storage(tmp_path: Path) -> FilesystemStorage:
    """Minimal FilesystemStorage using the real waterfall implementation/sources
    element types (environment, deployment, source) so list_environments has
    something realistic to group.
    """
    (tmp_path / "methodology.yaml").write_text(
        """name: test
version: '1.0'
aspects:
  - name: implementation
    title: Implementation
    element_types:
      - name: environment
        title: Environment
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
      - name: deployment
        title: Deployment
        attributes:
          - name: version
            type: string
            title: Version
          - name: commit
            type: string
            title: Commit
          - name: deployed_at
            type: string
            title: Deployed at
          - name: build_artifact
            type: string
            title: Build artifact
          - name: deploy_status
            type: string
            title: "Deploy status: deploying, live, failed, rolled_back"
          - name: change_id
            type: string
            title: "Change request (IMP-*) this deployment delivers"
      - name: code_artifact
        title: Code Artifact
    relationship_types:
      - name: deployed_to
        title: Deployed to environment
        source_aspects: [implementation]
        target_aspects: [implementation]
        cardinality: many-to-many
  - name: sources
    title: Sources
    element_types:
      - name: source
        title: Source
        attributes:
          - name: environment
            type: string
            title: Environment id
""",
        encoding="utf-8",
    )
    (tmp_path / "source").mkdir(exist_ok=True)
    return FilesystemStorage(tmp_path)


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
    def test_tools_listed_in_rw_mode(self, tmp_path: Path) -> None:
        _make_storage(tmp_path)
        handler = MCPHandler(project_path=tmp_path, writable=True)
        result = handler.handle_request("tools/list")
        names = {t["name"] for t in result["tools"]}
        assert {"journal_query", "projection_get", "list_environments"} <= names

    def test_tools_listed_in_ro_mode(self, tmp_path: Path) -> None:
        _make_storage(tmp_path)
        handler = MCPHandler(project_path=tmp_path, writable=False)
        result = handler.handle_request("tools/list")
        names = {t["name"] for t in result["tools"]}
        assert {"journal_query", "projection_get", "list_environments"} <= names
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
        data = _call(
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
            {"project_path": str(tmp_path), "limit": 3, "order": "desc"},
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


# ======================================================================
# list_environments
# ======================================================================


class TestListEnvironments:
    def _build_env_scenario(self, storage: FilesystemStorage) -> None:
        storage.write_element(
            Element(
                id="ENV-001",
                aspect="implementation",
                element_type="environment",
                title="Production",
                status=ElementStatus.CONFIRMED,
                attributes={
                    "kind": "prod",
                    "log_channel": "loki-prod",
                    "base_url": "https://prod.example.com",
                },
            )
        )
        storage.write_element(
            Element(
                id="ENV-002",
                aspect="implementation",
                element_type="environment",
                title="Staging",
                status=ElementStatus.CONFIRMED,
                attributes={
                    "kind": "staging",
                    "log_channel": "loki-staging",
                    "base_url": "https://staging.example.com",
                },
            )
        )
        storage.write_element(
            Element(
                id="DEP-001",
                aspect="implementation",
                element_type="deployment",
                title="Deploy to prod",
                status=ElementStatus.CONFIRMED,
                relationships={
                    "deployed_to": [
                        RelationshipEntry(role="deployed_to", target="ENV-001")
                    ]
                },
                attributes={
                    "version": "1.2.3",
                    "commit": "abc123",
                    "deployed_at": "2026-09-01T00:00:00Z",
                    "build_artifact": "BLD-001",
                    "deploy_status": "live",
                    "change_id": "IMP-CR-001",
                },
            )
        )
        storage.write_element(
            Element(
                id="DEP-002",
                aspect="implementation",
                element_type="deployment",
                title="Deploy to staging",
                status=ElementStatus.REVIEWED,
                relationships={
                    "deployed_to": [
                        RelationshipEntry(role="deployed_to", target="ENV-002")
                    ]
                },
                attributes={
                    "version": "1.2.4",
                    "commit": "def456",
                    "deployed_at": "2026-09-05T00:00:00Z",
                    "build_artifact": "BLD-002",
                    "deploy_status": "deploying",
                },
            )
        )
        storage.write_element(
            Element(
                id="DEP-003",
                aspect="implementation",
                element_type="deployment",
                title="Deploy nowhere",
                status=ElementStatus.DRAFT,
            )
        )
        # Two open SRC-BUG elements against ENV-001, one closed (deprecated,
        # must not count), and one on ENV-002.
        storage.write_element(
            Element(
                id="SRC-BUG-001",
                aspect="sources",
                element_type="source",
                title="500s on checkout",
                status=ElementStatus.REVIEWED,
                attributes={"environment": "ENV-001"},
            )
        )
        storage.write_element(
            Element(
                id="SRC-BUG-002",
                aspect="sources",
                element_type="source",
                title="Slow search",
                status=ElementStatus.DRAFT,
                attributes={"environment": "ENV-001"},
            )
        )
        storage.write_element(
            Element(
                id="SRC-BUG-003",
                aspect="sources",
                element_type="source",
                title="Old fixed bug",
                status=ElementStatus.DEPRECATED,
                attributes={"environment": "ENV-001"},
            )
        )
        storage.write_element(
            Element(
                id="SRC-BUG-004",
                aspect="sources",
                element_type="source",
                title="Staging flake",
                status=ElementStatus.REVIEWED,
                attributes={"environment": "ENV-002"},
            )
        )

    def test_grouping_and_bugs_open(self, tmp_path: Path) -> None:
        storage = _make_storage(tmp_path)
        self._build_env_scenario(storage)

        handler = MCPHandler(project_path=tmp_path, writable=False)
        data = _call(
            handler, "list_environments", {"project_path": str(tmp_path)}
        )

        envs_by_id = {e["id"]: e for e in data["environments"]}
        assert set(envs_by_id) == {"ENV-001", "ENV-002"}

        env1 = envs_by_id["ENV-001"]
        assert env1["title"] == "Production"
        assert env1["status"] == "confirmed"
        assert {d["id"] for d in env1["deployments"]} == {"DEP-001"}
        # SRC-BUG-001, SRC-BUG-002 count; the deprecated SRC-BUG-003 does not.
        assert env1["bugs_open"] == 2

        env2 = envs_by_id["ENV-002"]
        assert {d["id"] for d in env2["deployments"]} == {"DEP-002"}
        assert env2["bugs_open"] == 1

        assert {d["id"] for d in data["deployments_unassigned"]} == {"DEP-003"}

        # Methodology-declared attributes are read back verbatim.
        assert env1["kind"] == "prod"
        assert env1["log_channel"] == "loki-prod"
        assert env1["base_url"] == "https://prod.example.com"
        dep1 = env1["deployments"][0]
        assert dep1["version"] == "1.2.3"
        assert dep1["commit"] == "abc123"
        assert dep1["deployed_at"] == "2026-09-01T00:00:00Z"
        assert dep1["build_artifact"] == "BLD-001"
        assert dep1["change_id"] == "IMP-CR-001"
        # The deployment's own `deploy_status` attribute is reported under
        # the output key "status" — NOT the element's lifecycle status
        # (`confirmed`, from DEP-001's own `status=ElementStatus.CONFIRMED`
        # above), which stays invisible here on purpose.
        assert dep1["status"] == "live"

        assert env2["kind"] == "staging"
        assert env2["log_channel"] == "loki-staging"
        assert env2["base_url"] == "https://staging.example.com"
        dep2 = env2["deployments"][0]
        assert dep2["version"] == "1.2.4"
        assert dep2["commit"] == "def456"
        assert dep2["deployed_at"] == "2026-09-05T00:00:00Z"
        assert dep2["build_artifact"] == "BLD-002"
        assert dep2["status"] == "deploying"

    def test_no_environments_returns_empty_lists(self, tmp_path: Path) -> None:
        _make_storage(tmp_path)
        handler = MCPHandler(project_path=tmp_path, writable=False)
        data = _call(
            handler, "list_environments", {"project_path": str(tmp_path)}
        )
        assert data == {"environments": [], "deployments_unassigned": []}
