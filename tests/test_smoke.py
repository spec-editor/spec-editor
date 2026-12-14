"""Smoke tests — verify all CLI commands register and don't crash on --help."""

import pytest
from click.testing import CliRunner

from src.main import cli
from src.tracing import verifies


@pytest.fixture
def runner(monkeypatch):
    """CLI smoke checks do not depend on host port occupancy."""
    # These commands record ports but never start a listener. Port probing is
    # covered by the project registry tests.
    monkeypatch.setattr("src.config.project_registry._port_free", lambda port: True)
    return CliRunner()


class TestCLICommandsExist:
    """All commands should register and show --help without errors."""

    def test_cli_help(self, runner):
        result = runner.invoke(cli, ["--help"])
        assert result.exit_code == 0

    def test_init_help(self, runner):
        result = runner.invoke(cli, ["init", "--help"])
        assert result.exit_code == 0

    def test_run_help(self, runner):
        # The DialogueManager ``run`` command is gone; agents start the loop.
        result = runner.invoke(cli, ["agents", "--help"])
        assert result.exit_code == 0

    def test_validate_help(self, runner):
        result = runner.invoke(cli, ["validate", "--help"])
        assert result.exit_code == 0

    def test_status_help(self, runner):
        result = runner.invoke(cli, ["status", "--help"])
        assert result.exit_code == 0

    # test_log_help is covered by the plugin's own test suite ("log" —
    # a per-agent log tailer — is plugin-owned).

    def test_export_help(self, runner):
        result = runner.invoke(cli, ["export", "--help"])
        assert result.exit_code == 0

    def test_analyze_help(self, runner):
        result = runner.invoke(cli, ["source", "add", "--help"])
        assert result.exit_code == 0

    def test_view_help(self, runner):
        result = runner.invoke(cli, ["view", "--help"])
        assert result.exit_code == 0

    def test_demo_help(self, runner):
        result = runner.invoke(cli, ["demo", "--help"])
        assert result.exit_code == 0

    def test_decisions_help(self, runner):
        result = runner.invoke(cli, ["adaptation", "--help"])
        assert result.exit_code == 0

    def test_context_help(self, runner):
        result = runner.invoke(cli, ["context", "--help"])
        assert result.exit_code == 0

    def test_questions_help(self, runner):
        result = runner.invoke(cli, ["questions", "--help"])
        assert result.exit_code == 0

    def test_deprecate_help(self, runner):
        result = runner.invoke(cli, ["element", "deprecate", "--help"])
        assert result.exit_code == 0

    def test_restore_help(self, runner):
        result = runner.invoke(cli, ["element", "restore", "--help"])
        assert result.exit_code == 0

    def test_hooks_help(self, runner):
        result = runner.invoke(cli, ["source", "listen", "--help"])
        assert result.exit_code == 0

    def test_mcp_help(self, runner):
        result = runner.invoke(cli, ["mcp", "--help"])
        assert result.exit_code == 0


class TestSmokeCommands:
    """Basic commands with default args should not crash."""

    def test_demo_runs(self, runner, tmp_path):
        # ``demo`` is a group now; its one command records a scenario on a stand.
        result = runner.invoke(cli, ["demo", "record", "--help"])
        assert result.exit_code == 0

    def test_init_creates_project(self, runner, tmp_path):
        proj = tmp_path / "test-proj"
        result = runner.invoke(cli, ["init", "-p", str(proj), "--non-interactive"])
        assert result.exit_code == 0
        assert (proj / "methodology.yaml").exists()
        assert (proj / "agents.yaml").exists()
        assert (proj / "source").is_dir()
        assert (proj / "sources_raw").is_dir()

    def test_status_on_empty_project(self, runner, tmp_path):
        proj = tmp_path / "test-proj"
        runner.invoke(cli, ["init", "-p", str(proj), "--non-interactive"])
        result = runner.invoke(cli, ["status", "-p", str(proj)])
        assert result.exit_code == 0

    def test_validate_on_empty_project(self, runner, tmp_path):
        proj = tmp_path / "test-proj"
        runner.invoke(cli, ["init", "-p", str(proj), "--non-interactive"])
        result = runner.invoke(cli, ["validate", "-p", str(proj)])
        assert result.exit_code == 0


@verifies("COM-2315", note="validate on a fresh init warns about no field init wrote.")
def test_init_written_fields_known(runner, tmp_path):
    """"""
    import yaml
    from structlog.testing import capture_logs

    from src.config import layered_settings, unknown_fields
    from src.config.layered_settings import PROJECT_KEYS

    proj = tmp_path / "test-proj"
    assert (
        runner.invoke(cli, ["init", "-p", str(proj), "--non-interactive"]).exit_code
        == 0
    )
    written = yaml.safe_load((proj / "local.yaml").read_text(encoding="utf-8"))
    assert "methodology_file" in written
    assert set(written) <= PROJECT_KEYS, set(written) - PROJECT_KEYS

    layered_settings._WARNED.clear()
    unknown_fields.reset_unknown_field_reports()
    with capture_logs() as logs:
        result = runner.invoke(cli, ["validate", "-p", str(proj)])
    assert result.exit_code == 0, result.output
    skipped = [e for e in logs if e.get("event") == unknown_fields.UNKNOWN_FIELD_EVENT]
    assert not skipped, skipped
    assert "config_unknown_field_skipped" not in result.output


_STATUS_FIELDS = {"id", "title", "aspect", "type", "status", "parent"}


@pytest.fixture
def status_project(runner, tmp_path, monkeypatch):
    """A fresh project holding 50 elements, HOST-local made by init included."""
    from src.storage.filesystem import shared_storage
    from src.storage.models import Element

    # A wide console keeps ids in table cells from being truncated.
    monkeypatch.setattr("src.cli.commands_core.console.width", 200)
    proj = tmp_path / "test-proj"
    init = runner.invoke(cli, ["init", "-p", str(proj), "--non-interactive"])
    assert init.exit_code == 0, init.output
    storage = shared_storage(proj)
    # Keyed in listing order (aspect, id).
    ids = {"implementation": ["HOST-local"], "modules": [], "user_scenarios": []}
    for aspect, prefix, kind, count in (
        ("modules", "MOD", "module", 25),
        ("user_scenarios", "SCN", "scenario", 24),
    ):
        for n in range(1, count + 1):
            element_id = f"{prefix}-{n:03d}"
            storage.write_element(
                Element(
                    id=element_id,
                    title=f"Item {n}",
                    aspect=aspect,
                    element_type=kind,
                    content="Body",
                )
            )
            ids[aspect].append(element_id)
    return proj, ids


def _status_output(runner, proj, *args):
    # The group reads --json from sys.argv, which CliRunner does not set.
    env = {"SPEC_EDITOR_QUIET": "1"} if "--json" in args else {}
    result = runner.invoke(cli, ["status", "-p", str(proj), *args], env=env)
    assert result.exit_code == 0, result.output
    return result.stdout


def _all_ids(ids):
    return [i for group in ids.values() for i in group]


@verifies("COM-2804")
def test_status_summary_no_element_ids(runner, status_project):
    proj, ids = status_project
    out = _status_output(runner, proj)
    for expected in (
        "Pipeline: stopped",
        "Project:",
        "By status",
        "draft",
        "confirmed",
        "By aspect",
        "implementation",
        "modules",
        "user_scenarios",
        "Connectivity metrics",
        "Total elements",
    ):
        assert expected in out
    assert not [i for i in _all_ids(ids) if i in out]
    assert "Specification elements" not in out


@verifies("COM-2804")
def test_status_summary_json(runner, status_project):
    import json

    proj, ids = status_project
    out = _status_output(runner, proj, "--json")
    data = json.loads(out)
    assert data["project"] == str(proj.resolve())
    assert data["pipeline"]["state"] == "stopped"
    assert data["elements_by_status"] == {"confirmed": 1, "draft": 49}
    assert data["elements_by_aspect"] == {
        "implementation": 1,
        "modules": 25,
        "user_scenarios": 24,
    }
    assert data["metrics"]["total_elements"] == 50
    assert "elements" not in data
    assert not [i for i in _all_ids(ids) if i in out]

    for flag in ("--metrics", "-m"):
        result = runner.invoke(cli, ["status", "-p", str(proj), flag])
        assert result.exit_code == 2, result.output
        assert "No such option" in result.output and flag in result.output, (
            result.output
        )


@verifies("COM-2805")
def test_status_list_all_elements(runner, status_project):
    import json

    proj, ids = status_project
    out = _status_output(runner, proj, "--list")
    assert "Specification elements (50)" in out, out
    assert not [i for i in _all_ids(ids) if i not in out]

    rows = json.loads(_status_output(runner, proj, "--list", "--json"))["elements"]
    assert [r["id"] for r in rows] == _all_ids(ids)
    assert all(set(r) == _STATUS_FIELDS for r in rows)


@verifies("COM-2805")
def test_status_list_aspect_filter(runner, status_project):
    import json

    proj, ids = status_project
    out = _status_output(runner, proj, "--list", "--aspect", "modules")
    assert "Specification elements (25)" in out
    assert not [i for i in ids["modules"] if i not in out]
    others = ids["implementation"] + ids["user_scenarios"]
    assert not [i for i in others if i in out]

    data = json.loads(
        _status_output(runner, proj, "--list", "--aspect", "modules", "--json")
    )
    assert [r["id"] for r in data["elements"]] == ids["modules"]
    assert all(set(r) == _STATUS_FIELDS for r in data["elements"])

    for extra in ((), ("--json",)):
        unlisted = _status_output(runner, proj, "--aspect", "modules", *extra)
        assert not [i for i in _all_ids(ids) if i in unlisted]


@verifies("COM-2804")
def test_status_coverage_label_reviewed_only(runner, tmp_path, monkeypatch):
    from src.storage.filesystem import shared_storage
    from src.storage.models import Element, ElementStatus

    monkeypatch.setattr("src.cli.commands_core.console.width", 200)
    proj = tmp_path / "reviewed-only-proj"
    init = runner.invoke(cli, ["init", "-p", str(proj), "--non-interactive"])
    assert init.exit_code == 0, init.output

    storage = shared_storage(proj)
    for existing in storage.list_all():
        element = storage.read_element(existing.id)
        element.status = ElementStatus.REVIEWED
        storage.write_element(element, actor="test")
    for n in range(1, 4):
        storage.write_element(
            Element(
                id=f"MOD-{n:03d}",
                title=f"Reviewed module {n}",
                aspect="modules",
                element_type="module",
                status=ElementStatus.REVIEWED,
                content="Body",
            )
        )

    out = _status_output(runner, proj)
    coverage_lines = [line for line in out.splitlines() if "Coverage" in line]
    assert coverage_lines, out
    assert all("confirmed" not in line.lower() for line in coverage_lines), out
    assert any(
        "Coverage (reviewed)" in line and "100.00%" in line for line in coverage_lines
    ), out
    assert "confirmed" not in out.lower(), out
