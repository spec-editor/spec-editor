"""init yields a working project: git root, .gitignore, no foreign scaffolds."""

from click.testing import CliRunner

from src.cli.commands import cli
from src.tracing import implements_module, verifies

implements_module("COM-1350")


def test_init_working_project(tmp_path):
    result = CliRunner().invoke(
        cli, ["init", "--path", str(tmp_path), "--non-interactive"]
    )
    assert result.exit_code == 0, result.output
    assert (tmp_path / ".git").exists()
    assert ".env" in (tmp_path / ".gitignore").read_text()
    assert (tmp_path / "aspects").is_dir()
    assert not (tmp_path / "packages").exists()


@verifies("COM-2656")
def test_init_routes_reengineer_to_strong_high_effort(tmp_path):
    import yaml

    result = CliRunner().invoke(
        cli, ["init", "--path", str(tmp_path), "--non-interactive"]
    )
    assert result.exit_code == 0, result.output
    roles = yaml.safe_load((tmp_path / "local.yaml").read_text())["roles"]
    assert roles["reengineer"]["llm"] == {
        "model": "subscription-strong",
        "effort": "high",
    }


def test_init_registry_and_python3(tmp_path, monkeypatch):
    import subprocess

    import yaml

    from src.agents import test_utils
    from src.cli.commands_init import PIPELINE_ROLES
    from src.journal import store
    from tests.registry_stub import register_engine

    project = tmp_path / "project"
    register_engine(monkeypatch, tmp_path, "project", project)
    result = CliRunner().invoke(
        cli, ["init", "--path", str(project), "--non-interactive"]
    )
    assert result.exit_code == 0, result.output
    assert (project / "project.yaml").is_file()
    assert store.is_enabled(project)
    models = yaml.safe_load((project / "config" / "llm.models.yaml").read_text())
    assert models["default_provider"] == {"provider": "claude-code"}
    roles = yaml.safe_load((project / "local.yaml").read_text()).get("roles", {})
    assert roles
    # Every pipeline role plus every role local.yaml routes (COM-1282, COM-877).
    assert all(
        record["allowed_roles"][: len(PIPELINE_ROLES)] == PIPELINE_ROLES
        and set(roles) <= set(record["allowed_roles"])
        for record in models["models"]
    )
    assert subprocess.run(
        ["git", "log", "--oneline"], cwd=project, capture_output=True, text=True
    ).stdout.strip()
    monkeypatch.setattr(
        test_utils.shutil, "which", lambda name: None if name == "python" else "/x"
    )
    assert test_utils.python_command() == "python3"


def test_new_project_from_zero(tmp_path):
    runner = CliRunner()
    assert (
        runner.invoke(
            cli, ["init", "--path", str(tmp_path), "--non-interactive"]
        ).exit_code
        == 0
    )
    result = runner.invoke(cli, ["validate", "-p", str(tmp_path)])
    assert result.exit_code == 0, result.output


@verifies("COM-2257.write_ignore_rules", "COM-1323")
def test_init_working_project_preserves_parent_repository(tmp_path, monkeypatch):
    """"""
    import subprocess

    from src.config.project_runtime_paths import PROJECT_RUNTIME_PATHS
    from tests.registry_stub import register_engine

    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / ".gitignore").write_text("owner-ignore\n")
    child = tmp_path / "child"
    register_engine(monkeypatch, tmp_path, "child", child)
    result = CliRunner().invoke(cli, ["init", "-p", str(child), "--non-interactive"])
    assert result.exit_code == 0, result.output
    assert not (child / ".git").exists()
    # Runtime paths, client files with absolute machine paths and the task queue.
    assert set((child / ".gitignore").read_text().splitlines()) == {
        *PROJECT_RUNTIME_PATHS,
        ".cursor/mcp.json",
        ".junie/mcp/mcp.json",
        ".mcp.json",
        ".vscode/mcp.json",
        "opencode.json",
        "tasks/",
    }
    assert (tmp_path / ".gitignore").read_text() == "owner-ignore\n"
    assert not subprocess.run(
        ["git", "ls-files"], cwd=tmp_path, capture_output=True, text=True
    ).stdout


def test_init_working_project_keeps_secrets_and_runtime_out_of_commit(tmp_path):
    import subprocess

    (tmp_path / ".env").write_text("SECRET=private\n")
    result = CliRunner().invoke(cli, ["init", "-p", str(tmp_path), "--non-interactive"])
    assert result.exit_code == 0, result.output
    tracked = subprocess.run(
        ["git", "ls-files"], cwd=tmp_path, capture_output=True, text=True, check=True
    ).stdout.splitlines()
    assert "project.yaml" in tracked and "config/llm.models.yaml" in tracked
    assert ".env" not in tracked and "local.yaml" not in tracked
    assert not any(
        path.startswith(("runtime/", "logs/", ".spec-editor/")) for path in tracked
    )
    assert "deepseek" not in (tmp_path / "agents.yaml").read_text()
    assert "config_dir" in result.output


def test_init_registry_and_python3_executes_with_python3_only(tmp_path, monkeypatch):
    import os
    import sys

    from src.agents.test_utils import python_command, run_task_command

    binary = tmp_path / "bin"
    binary.mkdir()
    (binary / "python3").symlink_to(sys.executable)
    monkeypatch.setenv("PATH", str(binary))
    assert python_command() == "python3"
    result = run_task_command(
        [python_command(), "-c", "print('worker-ready')"], os.fspath(tmp_path), 10
    )
    assert result.returncode == 0 and result.stdout.strip() == "worker-ready"


@verifies("COM-2492")
def test_init_scaffolds_eligible_test_host(tmp_path):
    """

    The public test checks the scaffold with the public API only; the eligibility and build-report
    checks of the delivery extension live with that extension's own tests.
    """
    import subprocess

    from src.storage.filesystem import shared_storage

    result = CliRunner().invoke(
        cli, ["init", "--path", str(tmp_path), "--non-interactive"]
    )
    assert result.exit_code == 0, result.output
    host = shared_storage(tmp_path).read_element("HOST-local")
    assert host.attributes["kind"] == "test"
    assert str(host.attributes["deploy_command"]).strip()
    out = subprocess.run(
        host.attributes["deploy_command"],
        shell=True,
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert "bundle_sha256=" in out and "built_at=" in out


@verifies("COM-2785")
def test_reinit_leaves_out_roles_kept_llm_models_disallows(tmp_path):
    import yaml

    runner = CliRunner()
    args = ["init", "--path", str(tmp_path), "--non-interactive"]
    assert runner.invoke(cli, args).exit_code == 0
    registry = tmp_path / "config" / "llm.models.yaml"
    data = yaml.safe_load(registry.read_text())
    for record in data["models"]:
        record["allowed_roles"] = [
            r for r in record["allowed_roles"] if r != "reengineer"
        ]
    registry.write_text(yaml.safe_dump(data, sort_keys=False))
    from src.cli.commands_init import reconcile_role_routes

    assert reconcile_role_routes(tmp_path) == ["reengineer"]
    roles = yaml.safe_load((tmp_path / "local.yaml").read_text())["roles"]
    assert "reengineer" not in roles


@verifies("COM-2786")
def test_reinit_takes_shipped_skills_and_keeps_project_files(tmp_path):
    runner = CliRunner()
    args = ["init", "--path", str(tmp_path), "--non-interactive"]
    assert runner.invoke(cli, args).exit_code == 0
    skill = next((tmp_path / "skills").glob("*/SKILL.md"))
    shipped = skill.read_text()
    skill.write_text("old project text")
    own = tmp_path / "skills" / "own" / "SKILL.md"
    own.parent.mkdir()
    own.write_text("mine")
    from src.cli.commands_init import sync_shipped_skills

    differing = sync_shipped_skills(tmp_path)
    assert skill.read_text() == shipped
    assert skill.with_name("SKILL.md.project").read_text() == "old project text"
    assert own.read_text() == "mine"
    assert differing == [f"skills/{skill.parent.name}/SKILL.md"]


@verifies("COM-600", note="init <folder> does what init -p <folder> does.")
def test_init_folder_argument(tmp_path, monkeypatch):
    """"""
    runner = CliRunner()
    created = []
    for name, target in (("argument", ["demo"]), ("option", ["-p", "demo"])):
        cwd = tmp_path / name
        cwd.mkdir()
        monkeypatch.chdir(cwd)
        result = runner.invoke(
            cli, ["init", *target, "--with-example", "--non-interactive"]
        )
        assert result.exit_code == 0, result.output
        assert (cwd / "demo" / "project.yaml").is_file()
        created.append(
            {
                p.relative_to(cwd).as_posix()
                for p in cwd.rglob("*")
                if p.is_file() and ".git" not in p.parts
            }
        )
    assert created[0] == created[1]

    both = runner.invoke(cli, ["init", "demo", "-p", "other", "--non-interactive"])
    assert both.exit_code == 2, both.output
    assert not (cwd / "other").exists()


@verifies("COM-2492", "COM-2492.scaffold_test_host")
def test_init_with_example_passes_validate_strict(tmp_path):
    import json

    runner = CliRunner()
    init_result = runner.invoke(
        cli, ["init", "-p", str(tmp_path), "--with-example", "--non-interactive"]
    )
    assert init_result.exit_code == 0, init_result.output

    strict_result = runner.invoke(cli, ["validate", "-p", str(tmp_path), "--strict"])
    assert strict_result.exit_code == 0, strict_result.output
    assert "attribute_undeclared" not in strict_result.output
    assert "shared_tree" not in strict_result.output

    json_result = runner.invoke(
        cli, ["validate", "-p", str(tmp_path), "--strict", "--json"]
    )
    assert json_result.exit_code == 0, json_result.output
    report = json.loads(json_result.output.strip().splitlines()[-1])["model"]
    assert report["passed"] is True
    assert report["errors"] == []
    assert report["warnings"] == []


@verifies("COM-600")
def test_cli_refused_and_dry_run_no_writes_and_plan(tmp_path, monkeypatch):
    import json

    runner = CliRunner()

    # Refused reengineer in an empty folder writes no files (no runtime/op_events.db).
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.chdir(empty)
    monkeypatch.delenv("SPEC_EDITOR_PROJECT", raising=False)
    refused = runner.invoke(cli, ["reengineer"])
    assert refused.exit_code == 1, refused.output
    assert "init" in refused.output.lower()
    assert list(empty.rglob("*")) == []

    refused_with_path = runner.invoke(cli, ["reengineer", "-p", str(empty)])
    assert refused_with_path.exit_code == 1, refused_with_path.output
    assert list(empty.rglob("*")) == []

    # init --dry-run --json on a new folder writes nothing and returns the plan in JSON.
    p2 = tmp_path / "p2"
    dry_new = runner.invoke(
        cli,
        [
            "init",
            str(p2),
            "--non-interactive",
            "--methodology",
            "waterfall",
            "--dry-run",
            "--json",
        ],
    )
    assert dry_new.exit_code == 0, dry_new.output
    plan = json.loads(dry_new.output)
    assert plan["ok"] is True
    assert plan["dry_run"] is True
    assert plan["project_path"] == str(p2.resolve())
    assert {
        "methodology.yaml",
        "local.yaml",
        "agents.yaml",
        "project.yaml",
        ".gitignore",
    } <= set(plan["files"])
    assert plan["settings"]["methodology"] == "waterfall"
    assert not p2.exists()

    # init --dry-run --json on an existing empty folder writes nothing (no op_events.db).
    p3 = tmp_path / "p3"
    p3.mkdir()
    dry_empty = runner.invoke(
        cli,
        [
            "init",
            str(p3),
            "--non-interactive",
            "--methodology",
            "waterfall",
            "--with-example",
            "--dry-run",
            "--json",
        ],
    )
    assert dry_empty.exit_code == 0, dry_empty.output
    plan3 = json.loads(dry_empty.output)
    assert plan3["ok"] is True
    assert plan3["dry_run"] is True
    assert "source/readme.md" in plan3["files"]
    assert plan3["settings"]["with_example"] is True
    assert list(p3.rglob("*")) == []

    # init --dry-run --json on an initialized folder also writes no runtime files.
    existing = tmp_path / "existing"
    existing.mkdir()
    (existing / "methodology.yaml").write_text("name: waterfall\n", encoding="utf-8")
    dry_existing = runner.invoke(
        cli,
        ["init", str(existing), "--non-interactive", "--dry-run", "--json"],
    )
    assert dry_existing.exit_code == 0, dry_existing.output
    plan_existing = json.loads(dry_existing.output)
    assert plan_existing["ok"] is True
    assert plan_existing["dry_run"] is True
    assert plan_existing["settings"]["is_reinit"] is True
    assert [p.relative_to(existing).as_posix() for p in existing.rglob("*")] == [
        "methodology.yaml"
    ]


@verifies("COM-2895", "COM-2895.require_tty_or_hint")
def test_init_without_tty_prints_non_interactive_hint(tmp_path):
    import json

    runner = CliRunner()
    demo = tmp_path / "demo"

    res = runner.invoke(cli, ["init", str(demo), "--with-example"])
    assert res.exit_code != 0, res.output
    assert "--non-interactive" in res.output
    assert "Aborted!" not in res.output
    assert not demo.exists()

    json_res = runner.invoke(cli, ["init", str(demo), "--with-example", "--json"])
    assert json_res.exit_code != 0, json_res.output
    payload = json.loads(json_res.output)
    assert payload["ok"] is False
    assert "--non-interactive" in payload["output"]
    assert "Aborted!" not in payload["output"]
    assert not demo.exists()


@verifies("COM-600")
def test_init_dry_run_empty_folder_stays_empty(tmp_path, monkeypatch):
    import json

    runner = CliRunner()
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.chdir(empty)
    monkeypatch.delenv("SPEC_EDITOR_PROJECT", raising=False)

    plain = runner.invoke(cli, ["init", "--dry-run"])
    assert plain.exit_code == 0, plain.output
    for expected in (
        "methodology.yaml",
        "local.yaml",
        "agents.yaml",
        "project.yaml",
        ".gitignore",
        "methodology:",
        "provider:",
        "Dry run",
    ):
        assert expected in plain.output, plain.output
    assert list(empty.rglob("*")) == []

    with_opts = runner.invoke(
        cli,
        [
            "init",
            "-p",
            str(empty),
            "--non-interactive",
            "--methodology",
            "waterfall",
            "--with-example",
            "--dry-run",
        ],
    )
    assert with_opts.exit_code == 0, with_opts.output
    assert "source/readme.md" in with_opts.output
    assert "methodology: waterfall" in with_opts.output
    assert list(empty.rglob("*")) == []

    as_json = runner.invoke(
        cli,
        [
            "init",
            str(empty),
            "--non-interactive",
            "--methodology",
            "waterfall",
            "--with-example",
            "--dry-run",
            "--json",
        ],
    )
    assert as_json.exit_code == 0, as_json.output
    payload = json.loads(as_json.output)
    assert payload["ok"] is True
    assert payload["dry_run"] is True
    assert "source/readme.md" in payload["files"]
    assert payload["settings"]["methodology"] == "waterfall"
    assert list(empty.rglob("*")) == []
