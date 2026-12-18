"""CLI fixture-repo tests for ``spec-editor impact`` (COM-2973)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from click.testing import CliRunner

from src.cli.commands import cli
from src.cli.commands_impact import impact_report
from src.tracing import verifies

_METHODOLOGY_YAML = """\
name: Sample Methodology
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


def _init_repo(tmp_path: Path) -> Path:
    project = tmp_path / "sample-repo"
    (project / "aspects" / "modules").mkdir(parents=True)
    (project / "src").mkdir(parents=True)
    (project / "methodology.yaml").write_text(_METHODOLOGY_YAML, encoding="utf-8")
    (project / ".gitignore").write_text("runtime/\n", encoding="utf-8")

    # Marker binding
    (project / "aspects" / "modules" / "COM-010.md").write_text(
        "---\n"
        "id: COM-010\n"
        "type: component\n"
        "title: Marker Service\n"
        "status: reviewed\n"
        "---\n\n"
        "Marker service spec.\n",
        encoding="utf-8",
    )
    (project / "src" / "marker_svc.py").write_text(
        "from src.tracing import implements\n\n"
        "@implements('COM-010')\n"
        "def handle() -> int:\n"
        "    return 1\n",
        encoding="utf-8",
    )

    # Symbol anchor binding
    (project / "aspects" / "modules" / "COM-011.md").write_text(
        "---\n"
        "id: COM-011\n"
        "type: component\n"
        "title: Anchor Service\n"
        "status: reviewed\n"
        "provenance:\n"
        "  symbol: src/anchor_svc.py::calculate\n"
        "---\n\n"
        "Anchor service spec.\n",
        encoding="utf-8",
    )
    (project / "src" / "anchor_svc.py").write_text(
        "def calculate(v: int) -> int:\n    return v * 2\n",
        encoding="utf-8",
    )

    # Declared code_locations binding
    (project / "aspects" / "modules" / "COM-012.md").write_text(
        "---\n"
        "id: COM-012\n"
        "type: component\n"
        "title: Code Location Service\n"
        "status: reviewed\n"
        "code_locations:\n"
        "  - src/loc_svc.py\n"
        "---\n\n"
        "Code location service spec.\n",
        encoding="utf-8",
    )
    (project / "src" / "loc_svc.py").write_text("LIMIT = 5\n", encoding="utf-8")

    # Provenance source binding
    (project / "aspects" / "modules" / "COM-013.md").write_text(
        "---\n"
        "id: COM-013\n"
        "type: component\n"
        "title: Provenance Service\n"
        "status: reviewed\n"
        "provenance:\n"
        "  source: src/prov_svc.py:1\n"
        "---\n\n"
        "Provenance service spec.\n",
        encoding="utf-8",
    )
    (project / "src" / "prov_svc.py").write_text("FLAG = True\n", encoding="utf-8")

    _git(project, "init")
    _git(project, "config", "user.email", "dev@example.com")
    _git(project, "config", "user.name", "Dev User")
    _git(project, "add", ".")
    _git(project, "commit", "-m", "initial")
    return project


@verifies("COM-2973", "COM-2973.impact_report", "COM-2973.impact_cmd")
def test_impact_cli_maps_all_binding_kinds_and_classifies_status(tmp_path: Path):
    project = _init_repo(tmp_path)

    # Update COM-010 code + spec; update code only for COM-011, COM-012, COM-013
    (project / "src" / "marker_svc.py").write_text(
        "from src.tracing import implements\n\n"
        "@implements('COM-010')\n"
        "def handle() -> int:\n"
        "    return 2\n",
        encoding="utf-8",
    )
    (project / "aspects" / "modules" / "COM-010.md").write_text(
        "---\n"
        "id: COM-010\n"
        "type: component\n"
        "title: Marker Service\n"
        "status: reviewed\n"
        "---\n\n"
        "Updated marker service spec.\n",
        encoding="utf-8",
    )
    (project / "src" / "anchor_svc.py").write_text(
        "def calculate(v: int) -> int:\n    return v * 3\n",
        encoding="utf-8",
    )
    (project / "src" / "loc_svc.py").write_text("LIMIT = 10\n", encoding="utf-8")
    (project / "src" / "prov_svc.py").write_text("FLAG = False\n", encoding="utf-8")
    _git(project, "add", ".")
    _git(project, "commit", "-m", "modify all four services")

    direct = impact_report(project, since="HEAD~1")
    assert direct["updated"] == ["COM-010"]
    assert direct["unchanged"] == ["COM-011", "COM-012", "COM-013"]

    runner = CliRunner()
    # Default warning mode exits 0
    warn_res = runner.invoke(
        cli,
        ["impact", "-p", str(project), "--since", "HEAD~1"],
        env={"SPEC_EDITOR_QUIET": "1"},
    )
    assert warn_res.exit_code == 0, warn_res.output
    assert "UPDATED: COM-010" in warn_res.output
    for eid in ("COM-011", "COM-012", "COM-013"):
        assert f"WARNING: {eid}" in warn_res.output
        assert "code changed, element unchanged" in warn_res.output

    # JSON output matches impact_report and exits 0 in warning mode
    json_res = runner.invoke(
        cli,
        ["impact", "-p", str(project), "--since", "HEAD~1", "--json"],
        env={"SPEC_EDITOR_QUIET": "1"},
    )
    assert json_res.exit_code == 0, json_res.output
    payload = json.loads(json_res.output)
    assert payload == direct
    by_id = {row["id"]: row for row in payload["elements"]}
    assert by_id["COM-010"]["matched_by"] == ["marker"]
    assert "symbol" in by_id["COM-011"]["matched_by"]
    assert by_id["COM-012"]["matched_by"] == ["code_location"]
    assert by_id["COM-013"]["matched_by"] == ["provenance"]

    # Fail-flag mode exits non-zero when any affected element is unchanged
    fail_res = runner.invoke(
        cli,
        ["impact", "-p", str(project), "--since", "HEAD~1", "--fail-on-unchanged"],
        env={"SPEC_EDITOR_QUIET": "1"},
    )
    assert fail_res.exit_code != 0, fail_res.output


@verifies("COM-2973", "COM-2973.impact_cmd")
def test_impact_cli_invalid_ref_exits_nonzero(tmp_path: Path):
    project = _init_repo(tmp_path)
    runner = CliRunner()
    res = runner.invoke(
        cli,
        ["impact", "-p", str(project), "--since", "does-not-exist-ref"],
        env={"SPEC_EDITOR_QUIET": "1"},
    )
    assert res.exit_code != 0
    assert "does-not-exist-ref" in res.output
