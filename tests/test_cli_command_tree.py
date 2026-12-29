"""CLI command-tree validator.






Walks the click tree and checks it against closed lists: a new top-level
command or group verb must be added here deliberately.
"""

import click
import pytest
from click.testing import CliRunner

from src.cli.commands import cli
from src.tracing import implements_module, verifies

implements_module("COM-596", "COM-597", "COM-600", "COM-601")


TOP_LEVEL_COMMANDS = {
    "account",
    "adaptation",
    "agents",
    "bonus",
    "build",
    "config",
    "context",
    "contribution",
    "demo",
    "diff",
    "element",
    "export",
    "fix",
    "gate",
    "impact",
    "init",
    "license",
    "log",
    "mcp",
    "memory",
    "methodology",
    "migrate",
    "ops",
    "pack",
    "plugins",
    "profile",
    "propose-starting-kpis",
    "publish",
    "questions",
    "reengineer",
    "source",
    "start",
    "stats",
    "status",
    "stop",
    "trace",
    "ui",
    "update",
    "validate",
    "view",
    "vscode",
    "widget",
}

GROUP_VERBS = {
    "account": {
        "disable",
        "enable",
        "list",
        "login",
        "logout",
        "models",
        "probe",
        "setup",
        "show",
        "status",
    },
    "adaptation": {"bootstrap", "log", "resume"},
    "bonus": {"join", "leave", "status"},
    "build": {"hotfix"},
    "config": {"host", "modules"},
    "contribution": {"limits", "off", "on", "queue", "status", "usage"},
    "element": {"add", "deprecate", "restore", "write-many"},
    "export": set(),
    "gate": {"hold", "release"},
    "license": {"activate", "deactivate", "status"},
    "mcp": {"install"},
    "memory": {"approve", "log", "pending", "rebuild-episodic", "reject", "rollback"},
    "methodology": {"generate", "list", "upgrade"},
    "ops": {
        "adaptation",
        "context",
        "element",
        "gate",
        "log",
        "memory",
        "profile",
        "stats",
        "trace",
    },
    "pack": {"install", "list", "remove"},
    "plugins": {"disable", "enable", "list", "set"},
    "profile": {"capture", "targets"},
    "questions": {"answer", "dismiss", "list"},
    "source": {
        "add",
        "archive",
        "cleanup",
        "import",
        "list",
        "listen",
        "sync",
        "unarchive",
    },
    "stats": {"funnel", "kpis", "tools"},
    "trace": {"get", "list", "set"},
    "vscode": {"install", "status"},
}

REMOVED = [
    ["up"],
    ["down"],
    ["project"],
    ["engine"],
    ["dispatcher"],
    ["resources"],
    ["chatgpt"],
    ["setup-account"],
    ["archive-sources"],
    ["unarchive"],
    ["set-trace"],
    ["agent"],
    ["agent", "status"],
    ["agent", "coding"],
    ["logs"],
    ["log-clear"],
]


def _core_names(group):
    """Names of core commands; plugin-contributed ones are covered by the plugin's tests."""
    return {
        n
        for n, c in group.commands.items()
        if (getattr(c.callback, "__module__", "") or "src.").startswith("src.")
    }


def test_top_level_commands_closed():
    names = _core_names(cli)
    unexpected = names - TOP_LEVEL_COMMANDS
    missing = TOP_LEVEL_COMMANDS - set(cli.commands)
    assert not unexpected and not missing, (unexpected, missing)
    assert "run" not in cli.commands


def test_group_verbs_closed():
    groups = {
        n: c
        for n, c in cli.commands.items()
        if isinstance(c, click.Group) and n in _core_names(cli)
    }
    for name, group in groups.items():
        expected = GROUP_VERBS.get(name)
        if name == "agents":
            continue  # verbs owned by COM-591..COM-595
        assert expected is not None, f"group {name!r} is not in the closed list"
        assert _core_names(group) == expected, name
    for name in GROUP_VERBS:
        assert name in groups


def test_cli_legacy_agent_removed():
    runner = CliRunner()
    for args in REMOVED:
        result = runner.invoke(cli, args)
        assert result.exit_code != 0, args
        assert "No such command" in result.output, args


def test_new_commands_present():
    runner = CliRunner()
    for args in (["agents", "--help"], ["source", "--help"]):
        assert runner.invoke(cli, args).exit_code == 0, args
    out = runner.invoke(cli, ["agents", "stop", "--help"]).output
    assert "--dry-run" in out and "--force" in out and "--cut" in out


def test_moved_commands_under_groups():
    runner = CliRunner()
    for group, verbs in GROUP_VERBS.items():
        for verb in verbs:
            assert runner.invoke(cli, [group, verb, "--help"]).exit_code == 0, (
                group,
                verb,
            )


@verifies("COM-774", note="no top-level shutdown, no agents drain, no alias.")
def test_cli_shutdown_and_drain_removed():
    """"""
    assert CliRunner().invoke(cli, ["shutdown"]).exit_code != 0
    assert CliRunner().invoke(cli, ["agents", "drain"]).exit_code != 0


# Core commands that write data (files, model, queue, processes): each has --dry-run.
MUTATING = {
    ("init",),
    ("fix",),
    ("migrate",),
    ("reengineer",),
    ("propose-starting-kpis",),
    ("validate",),
    ("view",),
    ("demo",),
    ("export",),
    ("config",),
    ("start",),
    ("stop",),
    ("agents", "start"),
    ("agents", "stop"),
    ("agents", "cancel"),
    ("agents", "restart"),
    ("agents", "slots", "set"),
    ("element", "add"),
    ("element", "write-many"),
    ("element", "deprecate"),
    ("element", "restore"),
    ("questions", "answer"),
    ("questions", "dismiss"),
    ("source", "add"),
    ("source", "import"),
    ("source", "sync"),
    ("source", "listen"),
    ("source", "cleanup"),
    ("source", "archive"),
    ("source", "unarchive"),
    ("methodology", "generate"),
    ("methodology", "upgrade"),
    ("memory", "approve"),
    ("memory", "reject"),
    ("memory", "rollback"),
    ("memory", "rebuild-episodic"),
    ("license", "activate"),
    ("license", "deactivate"),
    ("vscode", "install"),
    ("mcp", "install"),
    ("config", "modules"),
    ("config", "host", "set"),
    ("trace", "set"),
    ("plugins", "enable"),
    ("plugins", "disable"),
    ("plugins", "set"),
    ("profile", "capture"),
    ("adaptation", "resume"),
    ("account", "disable"),
    ("account", "enable"),
    ("account", "login"),
    ("account", "logout"),
    ("account", "setup"),
    ("build", "hotfix"),
    ("gate", "hold"),
    ("gate", "release"),
    ("contribution", "on"),
    ("contribution", "off"),
    ("contribution", "limits"),
    ("contribution", "queue"),
}
_OPS_SUBTREES = {
    "adaptation",
    "context",
    "element",
    "gate",
    "log",
    "memory",
    "profile",
    "stats",
    "trace",
}
MUTATING |= {("ops", *p) for p in MUTATING if p[0] in _OPS_SUBTREES}
# Core commands that prompt the user: each has --yes.
INTERACTIVE = {
    ("init",),
    ("migrate",),
    ("config",),
    ("config", "modules"),
    ("methodology", "generate"),
    ("agents", "restart"),
    ("account", "setup"),
}


def _core(cmd):
    """A core command: its callback lives in the CLI package (plugins test their own)."""
    return (getattr(cmd.callback, "__module__", "") or "").startswith("src.cli.")


def _commands(group, prefix=()):
    """Every runnable command under ``group``: each verb, and each group that
    runs on its own (``invoke_without_command``), such as ``mcp`` or ``config``."""
    for name, cmd in group.commands.items():
        path = prefix + (name,)
        if isinstance(cmd, click.Group):
            if cmd.invoke_without_command:
                yield path, cmd
            yield from _commands(cmd, path)
        else:
            yield path, cmd


@verifies("COM-600", note="every core command, no exemption list.")
def test_cli_common_options():
    """"""
    problems = []
    checked = set()
    for path, cmd in _commands(cli):
        if not _core(cmd):
            continue
        checked.add(path)
        opts = {o for p in cmd.params for o in p.opts}
        need = {"--path", "-p", "--json"}
        if path in MUTATING:
            need.add("--dry-run")
        if path in INTERACTIVE:
            need.add("--yes")
        if need - opts:
            problems.append((path, sorted(need - opts)))
        if "--project" in opts:
            problems.append((path, "--project"))
    assert not problems, problems
    # The walk reaches the commands that used to be skipped.
    for path in [
        ("mcp",),
        ("ui",),
        ("config",),
        ("agents", "start"),
        ("agents", "slots", "set"),
        ("license", "status"),
        ("vscode", "install"),
        ("config", "host", "set"),
        ("trace", "set"),
        ("plugins", "set"),
        ("profile", "capture"),
    ]:
        assert path in checked, path


@verifies("COM-600", note="--dry-run of gate, account and build writes nothing.")
def test_cli_common_options_dry_run_writes_nothing(tmp_path, monkeypatch):
    """"""
    from src.cli import commands_chatgpt
    from src.cli.commands_gate import held_tags
    from src.storage.archive import archive_sources

    def forbidden(*args, **kwargs):
        raise AssertionError("dry run signed out")

    monkeypatch.setattr(commands_chatgpt, "logout", forbidden)
    monkeypatch.delenv("SPEC_EDITOR_PROJECT", raising=False)
    project = tmp_path / "project"
    project.mkdir()
    runner = CliRunner()
    result = runner.invoke(
        cli, ["gate", "hold", "--tag", "x", "-p", str(project), "--dry-run"]
    )
    assert result.exit_code == 0, result.output
    assert "would hold x" in result.output
    assert held_tags(project) == []
    assert list(project.rglob("*")) == []
    result = runner.invoke(
        cli, ["account", "logout", "-p", str(project), "--dry-run", "--json"]
    )
    assert result.exit_code == 0, result.output
    assert "Would sign out" in result.output
    assert archive_sources(project, dry_run=True) == []
    assert list(project.rglob("*")) == []

    from src.build_hotfix import apply_build_hotfix

    target = project / "mod.py"
    target.write_text("a = 1\n")
    patch = "--- a/mod.py\n+++ b/mod.py\n@@ -1 +1 @@\n-a = 1\n+a = 2\n"
    events = []
    outcome = apply_build_hotfix(
        patch,
        role="owner",
        policy={"roles": ["owner"], "paths": ["mod.py"]},
        build_root=project,
        tree_root=project,
        emit=lambda kind, payload: events.append(kind),
        dry_run=True,
    )
    assert outcome.status == "dry-run", outcome.detail
    assert target.read_text() == "a = 1\n" and events == []
    assert list(project.rglob("*")) == [target]


@verifies("COM-600", note="--dry-run of the formerly skipped groups writes nothing.")
def test_cli_common_options_dry_run_formerly_exempt(tmp_path, monkeypatch):
    """"""
    monkeypatch.delenv("SPEC_EDITOR_PROJECT", raising=False)
    runner = CliRunner()
    empty = tmp_path / "empty"
    empty.mkdir()
    initialized = tmp_path / "initialized"
    initialized.mkdir()
    (initialized / "methodology.yaml").write_text("name: waterfall\n", encoding="utf-8")

    commands = (
        [
            "trace",
            "set",
            "MOD-001",
            "HOST-1",
            "debug",
            "-p",
            "{p}",
            "--dry-run",
            "--json",
        ],
        ["plugins", "set", "point", "impl", "-p", "{p}", "--dry-run", "--json"],
        ["plugins", "enable", "x", "-p", "{p}", "--dry-run"],
        ["config", "host", "set", "HOST-9", "-p", "{p}", "--dry-run", "--json"],
        ["config", "modules", "-p", "{p}", "--dry-run", "--yes", "--json"],
        ["profile", "capture", "-p", "{p}", "--dry-run", "--json"],
        ["agents", "cancel", "T-1", "-p", "{p}", "--dry-run", "--json"],
        ["export", "-p", "{p}", "-o", "{p}/out.md", "--dry-run"],
    )

    # Dry runs must write no files into the target folder (no project.yaml,
    # no runtime/, no journal databases, no aspects/, local.yaml, export or profile).
    for tpl in commands:
        argv = [arg.format(p=str(empty)) for arg in tpl]
        result = runner.invoke(cli, argv)
        assert result.exit_code == 0, (argv, result.output)
        assert "dry" in result.output.lower(), (argv, result.output)
        assert list(empty.rglob("*")) == [], (argv, list(empty.rglob("*")))

    # Same guarantee when the target folder is already an initialized project.
    for tpl in commands:
        argv = [arg.format(p=str(initialized)) for arg in tpl]
        result = runner.invoke(cli, argv)
        assert result.exit_code == 0, (argv, result.output)
        assert "dry" in result.output.lower(), (argv, result.output)
        assert [
            x.relative_to(initialized).as_posix()
            for x in sorted(initialized.rglob("*"))
        ] == ["methodology.yaml"], (argv, list(initialized.rglob("*")))
    assert (initialized / "methodology.yaml").read_text(encoding="utf-8") == (
        "name: waterfall\n"
    )


@verifies("COM-600", note="the dispatcher resolves the project before dispatch.")
@pytest.mark.parametrize(
    "argv",
    [
        ["init", "{p}"],
        ["init", "-p", "{p}"],
        ["validate", "--path={p}"],
        ["gate", "hold", "--tag", "x", "-p", "{p}"],
        ["config", "-p", "{p}", "host", "set"],
        ["account", "logout", "--path", "{p}"],
        ["account", "setup", "-p", "{p}"],
    ],
)
def test_cli_dispatcher_resolves_project(tmp_path, argv):
    """"""
    ctx = click.Context(cli)
    cli.resolve_command(ctx, [a.format(p=tmp_path) for a in argv])
    assert ctx.meta["explicit_project"] == tmp_path.resolve()


@verifies("COM-2896")
def test_cli_error_exits_nonzero_export_openapi(tmp_path):
    import json

    runner = CliRunner()
    init_res = runner.invoke(cli, ["init", "-p", str(tmp_path), "--non-interactive"])
    assert init_res.exit_code == 0, init_res.output

    result = runner.invoke(cli, ["export", "-p", str(tmp_path), "-f", "openapi"])
    assert result.exit_code != 0, result.output
    assert "service" in result.output.lower()

    json_res = runner.invoke(
        cli,
        ["export", "-p", str(tmp_path), "-f", "openapi", "--json"],
        env={"SPEC_EDITOR_QUIET": "1"},
    )
    assert json_res.exit_code != 0, json_res.output
    payload = json.loads(json_res.output)
    assert payload["ok"] is False
    assert "service" in payload["stdout"].lower()
