"""Unit tests for shared impact_report helper and impact_report MCP tool."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from click.testing import CliRunner

from src.cli.commands import cli
from src.code_index.impact import impact_report
from src.mcp.server_constants import _READ_ONLY_TOOLS, _READ_TOOLS
from src.mcp.server_handler import MCPHandler, impact_report_tool
from src.tracing import verifies

_METHODOLOGY_YAML = """\
name: Test Methodology
version: "1.0"
aspects:
  - name: modules
    title: Modules
    element_types:
      - name: component
        title: Component
        prefix: COM
"""


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    )


def _init_fixture_repo(tmp_path: Path) -> Path:
    project = tmp_path / "sample-project"
    (project / "aspects" / "modules").mkdir(parents=True)
    (project / "src").mkdir(parents=True)
    (project / "methodology.yaml").write_text(_METHODOLOGY_YAML, encoding="utf-8")

    # COM-001: linked via @implements marker in src/marked.py
    (project / "aspects" / "modules" / "COM-001.md").write_text(
        "---\n"
        "id: COM-001\n"
        "type: component\n"
        "title: Marked Component\n"
        "status: reviewed\n"
        "---\n\n"
        "Initial marked description.\n",
        encoding="utf-8",
    )
    (project / "src" / "marked.py").write_text(
        "from src.tracing import implements\n\n"
        "@implements('COM-001')\n"
        "def run_marked() -> int:\n"
        "    return 1\n",
        encoding="utf-8",
    )

    # COM-002: linked via provenance.symbol anchor in src/anchored.py
    (project / "aspects" / "modules" / "COM-002.md").write_text(
        "---\n"
        "id: COM-002\n"
        "type: component\n"
        "title: Anchored Component\n"
        "status: reviewed\n"
        "provenance:\n"
        "  symbol: src/anchored.py::compute_total\n"
        "---\n\n"
        "Initial anchored description.\n",
        encoding="utf-8",
    )
    (project / "src" / "anchored.py").write_text(
        "def compute_total(x: int) -> int:\n    return x + 1\n",
        encoding="utf-8",
    )

    # COM-003: linked via declared code_locations in src/located.py
    (project / "aspects" / "modules" / "COM-003.md").write_text(
        "---\n"
        "id: COM-003\n"
        "type: component\n"
        "title: Located Component\n"
        "status: reviewed\n"
        "code_locations:\n"
        "  - src/located.py\n"
        "---\n\n"
        "Initial located description.\n",
        encoding="utf-8",
    )
    (project / "src" / "located.py").write_text(
        "VALUE = 10\n",
        encoding="utf-8",
    )

    # COM-004: linked via @implements marker in src/untouched.py (will not change)
    (project / "aspects" / "modules" / "COM-004.md").write_text(
        "---\n"
        "id: COM-004\n"
        "type: component\n"
        "title: Untouched Component\n"
        "status: reviewed\n"
        "---\n\n"
        "Untouched description.\n",
        encoding="utf-8",
    )
    (project / "src" / "untouched.py").write_text(
        "from src.tracing import implements\n\n"
        "@implements('COM-004')\n"
        "def stay_put() -> int:\n"
        "    return 0\n",
        encoding="utf-8",
    )

    _git(project, "init")
    _git(project, "config", "user.email", "test@example.com")
    _git(project, "config", "user.name", "Test User")
    _git(project, "add", ".")
    _git(project, "commit", "-m", "initial")
    return project


@verifies("COM-2974", "COM-2974.impact_report_tool")
def test_impact_mcp_tool_reports_touched_elements(tmp_path: Path):
    """COM-2974.impact_report_tool returns the same impact report as impact_report."""
    project = _init_fixture_repo(tmp_path)

    # Change code for COM-001 (with spec update), COM-002 (without spec update),
    # and COM-003 (without spec update). Leave COM-004 untouched.
    (project / "src" / "marked.py").write_text(
        "from src.tracing import implements\n\n"
        "@implements('COM-001')\n"
        "def run_marked() -> int:\n"
        "    return 2\n",
        encoding="utf-8",
    )
    (project / "aspects" / "modules" / "COM-001.md").write_text(
        "---\n"
        "id: COM-001\n"
        "type: component\n"
        "title: Marked Component\n"
        "status: reviewed\n"
        "---\n\n"
        "Updated marked description.\n",
        encoding="utf-8",
    )
    (project / "src" / "anchored.py").write_text(
        "def compute_total(x: int) -> int:\n    return x + 2\n",
        encoding="utf-8",
    )
    (project / "src" / "located.py").write_text(
        "VALUE = 20\n",
        encoding="utf-8",
    )
    _git(project, "add", ".")
    _git(project, "commit", "-m", "change code and update COM-001")

    expected = impact_report(project, since="HEAD~1")
    direct_tool = impact_report_tool(str(project), since="HEAD~1")
    assert direct_tool == expected

    # Verify read-only MCP registration, schema annotations, and dispatch
    assert "impact_report" in _READ_TOOLS
    assert "impact_report" in _READ_ONLY_TOOLS

    handler = MCPHandler(project_path=project, writable=False)
    listed = handler.handle_request("tools/list")["tools"]
    schema = next((t for t in listed if t["name"] == "impact_report"), None)
    assert schema is not None
    assert schema["annotations"]["readOnlyHint"] is True
    assert schema["annotations"]["idempotentHint"] is True
    assert "since" in schema["inputSchema"]["properties"]

    call_resp = handler.handle_request(
        "tools/call",
        {
            "name": "impact_report",
            "arguments": {"project_path": str(project), "since": "HEAD~1"},
        },
    )
    assert not call_resp.get("isError"), call_resp
    mcp_payload = json.loads(call_resp["content"][0]["text"])
    assert mcp_payload == expected

    by_id = {row["id"]: row for row in mcp_payload["elements"]}
    assert set(by_id) == {"COM-001", "COM-002", "COM-003"}
    assert "COM-004" not in by_id

    assert mcp_payload["updated"] == ["COM-001"]
    assert mcp_payload["unchanged"] == ["COM-002", "COM-003"]
    assert mcp_payload["summary"] == {
        "changed_files": 4,
        "affected": 3,
        "unchanged": 2,
        "updated": 1,
    }

    assert by_id["COM-001"]["status"] == "updated"
    assert by_id["COM-001"]["element_changed"] is True
    assert by_id["COM-001"]["matched_by"] == ["marker"]
    assert by_id["COM-001"]["matched_files"] == ["src/marked.py"]

    assert by_id["COM-002"]["status"] == "unchanged"
    assert by_id["COM-002"]["element_changed"] is False
    assert "symbol" in by_id["COM-002"]["matched_by"]
    assert by_id["COM-002"]["matched_files"] == ["src/anchored.py"]

    assert by_id["COM-003"]["status"] == "unchanged"
    assert by_id["COM-003"]["element_changed"] is False
    assert by_id["COM-003"]["matched_by"] == ["code_location"]
    assert by_id["COM-003"]["matched_files"] == ["src/located.py"]


@verifies("COM-2973", "COM-2974")
def test_impact_report_working_tree_and_provenance(tmp_path: Path):
    """Uncommitted working-tree edits (default since=HEAD) and provenance.source are detected."""
    project = _init_fixture_repo(tmp_path)

    # Add an element linked via provenance.source and commit it
    (project / "aspects" / "modules" / "COM-005.md").write_text(
        "---\n"
        "id: COM-005\n"
        "type: component\n"
        "title: Provenance Component\n"
        "status: reviewed\n"
        "provenance:\n"
        "  source: src/prov.py:1\n"
        "---\n\n"
        "Provenance description.\n",
        encoding="utf-8",
    )
    (project / "src" / "prov.py").write_text("X = 1\n", encoding="utf-8")
    _git(project, "add", ".")
    _git(project, "commit", "-m", "add COM-005")

    # Uncommitted edit to src/prov.py only (default since="HEAD")
    (project / "src" / "prov.py").write_text("X = 2\n", encoding="utf-8")

    report = impact_report(project)
    assert report["since"] == "HEAD"
    assert report["unchanged"] == ["COM-005"]
    assert report["updated"] == []
    assert report["elements"][0]["matched_by"] == ["provenance"]
    assert report["elements"][0]["matched_files"] == ["src/prov.py"]


@verifies("COM-2974")
def test_impact_report_invalid_ref_returns_error(tmp_path: Path):
    """An unknown git ref returns an error dict instead of raising."""
    project = _init_fixture_repo(tmp_path)
    report = impact_report(project, since="nonexistent-ref-xyz")
    assert "error" in report
    assert "nonexistent-ref-xyz" in report["error"]


@verifies("COM-2973", "COM-2973.impact_report", "COM-2973.impact_cmd")
def test_impact_code_changed_element_unchanged(tmp_path: Path):
    """Changing a marked function and committing reports 'code changed, element unchanged'."""
    project = _init_fixture_repo(tmp_path)

    (project / "src" / "marked.py").write_text(
        "from src.tracing import implements\n\n"
        "@implements('COM-001')\n"
        "def run_marked() -> int:\n"
        "    return 99\n",
        encoding="utf-8",
    )
    _git(project, "add", ".")
    _git(project, "commit", "-m", "change marked function only")

    runner = CliRunner()
    result = runner.invoke(
        cli,
        ["impact", "-p", str(project), "--since", "HEAD~1"],
        env={"SPEC_EDITOR_QUIET": "1"},
    )
    assert result.exit_code == 0, result.output
    assert "COM-001" in result.output
    assert "code changed, element unchanged" in result.output
    assert "WARNING" in result.output

    json_result = runner.invoke(
        cli,
        ["impact", "-p", str(project), "--since", "HEAD~1", "--json"],
        env={"SPEC_EDITOR_QUIET": "1"},
    )
    assert json_result.exit_code == 0, json_result.output
    payload = json.loads(json_result.output)
    assert payload["unchanged"] == ["COM-001"]
    assert payload["updated"] == []


@verifies("COM-2973", "COM-2973.impact_report", "COM-2973.impact_cmd")
def test_impact_element_updated_in_same_commit(tmp_path: Path):
    """Changing the marked function and its element in the same commit lists it as updated."""
    project = _init_fixture_repo(tmp_path)

    (project / "src" / "marked.py").write_text(
        "from src.tracing import implements\n\n"
        "@implements('COM-001')\n"
        "def run_marked() -> int:\n"
        "    return 42\n",
        encoding="utf-8",
    )
    (project / "aspects" / "modules" / "COM-001.md").write_text(
        "---\n"
        "id: COM-001\n"
        "type: component\n"
        "title: Marked Component\n"
        "status: reviewed\n"
        "---\n\n"
        "Updated marked description in same commit.\n",
        encoding="utf-8",
    )
    _git(project, "add", ".")
    _git(project, "commit", "-m", "change marked function and COM-001")

    runner = CliRunner()
    result = runner.invoke(
        cli,
        ["impact", "-p", str(project), "--since", "HEAD~1"],
        env={"SPEC_EDITOR_QUIET": "1"},
    )
    assert result.exit_code == 0, result.output
    assert "COM-001" in result.output
    assert "updated" in result.output.lower()
    assert "WARNING" not in result.output
    assert "code changed, element unchanged" not in result.output

    # Even with --fail-on-unchanged, an updated element does not fail.
    strict_result = runner.invoke(
        cli,
        ["impact", "-p", str(project), "--since", "HEAD~1", "--fail-on-unchanged"],
        env={"SPEC_EDITOR_QUIET": "1"},
    )
    assert strict_result.exit_code == 0, strict_result.output


@verifies("COM-2973", "COM-2973.impact_report", "COM-2973.impact_cmd")
def test_impact_warn_default_and_fail_flag(tmp_path: Path):
    """Maps markers, anchors, and code locations; warns (exit 0) by default, fails with fail flag, and wires pre-commit & CI template."""
    project = _init_fixture_repo(tmp_path)

    (project / "src" / "marked.py").write_text(
        "from src.tracing import implements\n\n"
        "@implements('COM-001')\n"
        "def run_marked() -> int:\n"
        "    return 5\n",
        encoding="utf-8",
    )
    (project / "src" / "anchored.py").write_text(
        "def compute_total(x: int) -> int:\n    return x + 5\n",
        encoding="utf-8",
    )
    (project / "src" / "located.py").write_text(
        "VALUE = 50\n",
        encoding="utf-8",
    )
    _git(project, "add", ".")
    _git(
        project, "commit", "-m", "change code across marker, symbol, and code_location"
    )

    runner = CliRunner()
    warn_res = runner.invoke(
        cli,
        ["impact", "-p", str(project), "--since", "HEAD~1"],
        env={"SPEC_EDITOR_QUIET": "1"},
    )
    assert warn_res.exit_code == 0, warn_res.output
    for eid in ("COM-001", "COM-002", "COM-003"):
        assert eid in warn_res.output
    assert "COM-004" not in warn_res.output
    assert "code changed, element unchanged" in warn_res.output

    fail_res = runner.invoke(
        cli,
        ["impact", "-p", str(project), "--since", "HEAD~1", "--fail-on-unchanged"],
        env={"SPEC_EDITOR_QUIET": "1"},
    )
    assert fail_res.exit_code != 0, fail_res.output
    assert "COM-001" in fail_res.output

    strict_res = runner.invoke(
        cli,
        ["impact", "-p", str(project), "--since", "HEAD~1", "--strict"],
        env={"SPEC_EDITOR_QUIET": "1"},
    )
    assert strict_res.exit_code != 0, strict_res.output

    # Verify pre-commit hook sample and CI template invoke spec-editor impact in warning mode
    repo_root = Path(__file__).resolve().parents[2]
    pre_commit = (repo_root / ".pre-commit-hook.sample").read_text(encoding="utf-8")
    assert "spec-editor impact" in pre_commit
    assert "--fail-on-unchanged" in pre_commit

    ci_template = (repo_root / "docs" / "ci-template.yml").read_text(encoding="utf-8")
    assert "spec-editor impact" in ci_template
    assert "--fail-on-unchanged" in ci_template
