"""Project identity and initialization regressions."""

import re
from pathlib import Path

import click
import pytest
import yaml

from src.config.project_identity import load_project_identity, validate_project_key
from src.tracing import implements_module, verifies
from tests._methodology_fixture import SAMPLE_METHODOLOGY_PATH
from tests.needs_plugin import NEEDS_PLUGIN

implements_module("COM-1241", "COM-2817", "COM-385", "COM-609")


@pytest.fixture(autouse=True)
def _registry_home(tmp_path, monkeypatch):
    """Identity tests use an empty registry and deterministic available ports."""
    monkeypatch.setenv("SPEC_EDITOR_HOME", str(tmp_path))
    monkeypatch.setattr("src.config.project_registry._port_free", lambda port: True)


@verifies("REQ-159")
def test_ensure_project_identity_refuses_registry_outside_home(tmp_path, monkeypatch):
    """"""
    from src.config.project_identity import ensure_project_identity

    monkeypatch.setenv("SPEC_EDITOR_HOME", str(tmp_path / "installation"))
    proj = _project(tmp_path / "proj")
    with pytest.raises(ValueError, match="outside SPEC_EDITOR_HOME"):
        ensure_project_identity(proj, home_dir=tmp_path / "elsewhere")
    assert not (tmp_path / "elsewhere").exists()


def _project(path, key="demo", **extra):
    path.mkdir(parents=True)
    (path / "project.yaml").write_text(yaml.safe_dump({"key": key, **extra}))
    return path


def test_project_identity_rejects_forbidden_key():
    for reserved in ("analyze-source", "task", "tasks", "coder", "manager"):
        with pytest.raises(ValueError):
            validate_project_key(reserved)
    for malformed in ("Bad_Key", "Upper", "with space", "", "-bad-"):
        with pytest.raises(ValueError):
            validate_project_key(malformed)
    assert validate_project_key("my-app1") == "my-app1"


def test_project_identity_survives_move(tmp_path):
    a = _project(tmp_path / "a" / "app")
    first = load_project_identity(a)
    b = tmp_path / "b" / "app"
    b.parent.mkdir()
    a.rename(b)
    assert load_project_identity(b) == first
    assert first.statistics_id == load_project_identity(b).statistics_id


def test_project_identity_distinct_builds_dirs(tmp_path):
    x = load_project_identity(_project(tmp_path / "x" / "app", key="one"))
    y = load_project_identity(_project(tmp_path / "y" / "app", key="two"))
    assert x.builds_dir_name != y.builds_dir_name
    assert x.builds_dir_name == "builds/one"
    assert y.builds_dir_name == "builds/two"


def test_project_identity_name_logo_moved(tmp_path):
    p = _project(tmp_path / "p", name="Demo", logo="logo.svg")
    (p / "local.yaml").write_text("project:\n  name: Old\n  logo: old.svg\n")
    ident = load_project_identity(p)
    assert (ident.name, ident.logo) == ("Demo", "logo.svg")


def test_project_identity_project_slug_not_read(tmp_path):
    p = _project(tmp_path / "p")
    before = load_project_identity(p)
    (p / "local.yaml").write_text("project_slug: other\n")
    assert load_project_identity(p) == before


class _Store:
    def __init__(self, keys):
        self._keys = keys

    def keys(self, pattern):
        import fnmatch

        return [k for k in self._keys if fnmatch.fnmatchcase(k, pattern)]

    def length(self, key):
        return 1


def test_project_identity_created_at_start(tmp_path, monkeypatch):
    import json

    from src.config import project_identity as pi

    events = []
    monkeypatch.setattr(
        "src.tracing.emit_op_event",
        lambda ev, *a, **k: None if str(ev).startswith("op/") else events.append(ev),
    )
    proj, home = tmp_path / "p", tmp_path / "home"
    proj.mkdir()
    assert pi.ensure_project_identity(proj, home_dir=home) is True
    assert (proj / "project.yaml").is_file()
    assert json.loads((home / "projects.json").read_text())["se"]["home"] is True
    assert pi.ensure_project_identity(proj, home_dir=home) is False
    assert events == ["project/identity_created"]


def test_project_identity_created_at_start_reports_orphans(tmp_path, monkeypatch):
    from src.config import project_identity as pi

    events = []
    monkeypatch.setattr(
        "src.tracing.emit_op_event",
        lambda ev, *a, **k: None if str(ev).startswith("op/") else events.append(ev),
    )
    pi.ensure_project_identity(
        tmp_path, home_dir=tmp_path / "h", store=_Store(["tasks:1"])
    )
    assert "queue/orphaned-streams" in events


@verifies("COM-1284")
def test_project_identity_home_entry_when_file_exists(tmp_path, monkeypatch):
    """"""
    import json

    from src.config import project_identity as pi

    events = []
    monkeypatch.setattr(
        "src.tracing.emit_op_event",
        lambda ev, *a, **k: None if str(ev).startswith("op/") else events.append(ev),
    )
    proj, home = tmp_path / "p", tmp_path / "home"
    proj.mkdir()
    manifest = proj / "project.yaml"
    manifest.write_text("key: abc\nid: fixed\n")
    assert pi.ensure_project_identity(proj, home_dir=home) is False
    assert manifest.read_text() == "key: abc\nid: fixed\n"
    assert json.loads((home / "projects.json").read_text())["abc"]["home"] is True
    assert events == []


@verifies("COM-1288")
def test_project_identity_orphaned_streams_names_migration_command(
    tmp_path, monkeypatch
):
    """"""
    from src.config import project_identity as pi

    payloads = []
    monkeypatch.setattr(
        "src.tracing.emit_op_event",
        lambda ev, lvl, op, payload, **k: payloads.append((ev, payload)),
    )
    pi.ensure_project_identity(
        tmp_path, home_dir=tmp_path / "h", store=_Store(["tasks:1"])
    )
    assert (
        "queue/orphaned-streams",
        {
            "prefix": "",
            "entries": 1,
            "pending": 0,
            "migration": "spec-editor migrate project-identity",
        },
    ) in payloads


@verifies("COM-1284")
def test_project_identity_worker_start_without_project_yaml(tmp_path, monkeypatch):
    """"""
    from src.agents.events import queue_key_prefix
    from src.config import project_identity as pi

    monkeypatch.setattr("src.tracing.emit_op_event", lambda *a, **k: None)
    tmp_path = tmp_path / "uninitialized"
    tmp_path.mkdir()
    with pytest.raises(FileNotFoundError):
        queue_key_prefix(tmp_path)
    pi.ensure_project_identity(tmp_path, home_dir=tmp_path / "h")
    assert queue_key_prefix(tmp_path) == "se"


@verifies("COM-1284")
def test_project_identity_home_registry_entry_when_missing(tmp_path, monkeypatch):
    """"""
    import json

    from src.config import project_identity as pi

    events = []
    monkeypatch.setattr(
        "src.tracing.emit_op_event",
        lambda ev, *a, **k: None if str(ev).startswith("op/") else events.append(ev),
    )
    proj, home = tmp_path / "p", tmp_path / "home"
    proj.mkdir()
    home.mkdir()
    (home / "projects.json").write_text(json.dumps({"other": {"path": "/x"}}))
    manifest = proj / "project.yaml"
    manifest.write_text("key: mine\nid: fixed\n")
    assert pi.ensure_project_identity(proj, home_dir=home) is False
    assert manifest.read_text() == "key: mine\nid: fixed\n"
    reg = json.loads((home / "projects.json").read_text())
    assert reg["mine"]["home"] is True and "other" in reg
    assert "project/identity_created" not in events


class _QueueStore:
    """Streams as {name: (entries, pending)}; any mutation fails the test."""

    def __init__(self, streams):
        self.streams = dict(streams)

    def keys(self, pattern):
        import fnmatch

        return [k for k in self.streams if fnmatch.fnmatchcase(k, pattern)]

    def length(self, key):
        return self.streams[key][0]

    def pending(self, key):
        return self.streams[key][1]

    def rename(self, *a, **k):
        raise AssertionError("start-up path must not rename")

    def delete(self, *a, **k):
        raise AssertionError("start-up path must not delete")


def _capture(monkeypatch):
    events = []
    # Decorated operations also emit span bookkeeping (op/started, op/finished) through
    # emit_op_event; these tests assert the domain events only.
    monkeypatch.setattr(
        "src.tracing.emit_op_event",
        lambda ev, lvl, op, payload, **k: (
            None if str(ev).startswith("op/") else events.append((ev, payload))
        ),
    )
    return events


@verifies("COM-1288")
def test_report_orphaned_streams_content(tmp_path, monkeypatch):
    """"""
    from src.config.project_identity import MIGRATION_COMMAND, report_orphaned_streams

    events = _capture(monkeypatch)
    store = _QueueStore(
        {
            "old:tasks:coder": (3, 1),
            "old:tasks:tester": (2, 2),
            "tasks:coder": (4, 0),
            "demo:tasks:coder": (5, 1),
        }
    )
    reports = report_orphaned_streams(tmp_path, "demo", store)
    expected = [
        {"prefix": "", "entries": 4, "pending": 0, "migration": MIGRATION_COMMAND},
        {"prefix": "old", "entries": 5, "pending": 3, "migration": MIGRATION_COMMAND},
    ]
    assert sorted(reports, key=lambda r: r["prefix"]) == expected
    assert [e for e, _ in events] == ["queue/orphaned-streams"] * 2
    assert sorted((p for _, p in events), key=lambda r: r["prefix"]) == expected


@verifies("COM-1288")
def test_report_orphaned_streams_does_not_rename(tmp_path, monkeypatch):
    """"""
    from src.config.project_identity import report_orphaned_streams

    _capture(monkeypatch)
    store = _QueueStore({"old:tasks:coder": (3, 1), "demo:tasks:coder": (1, 0)})
    before = dict(store.streams)
    report_orphaned_streams(tmp_path, "demo", store)
    assert store.streams == before


@verifies("COM-1288")
def test_report_orphaned_streams_key_streams_empty_not_renamed(tmp_path, monkeypatch):
    """"""
    from src.config.project_identity import report_orphaned_streams

    events = _capture(monkeypatch)
    store = _QueueStore({"old:tasks:coder": (3, 1), "demo:tasks:coder": (0, 0)})
    reports = report_orphaned_streams(tmp_path, "demo", store)
    assert [(r["prefix"], r["entries"], r["pending"]) for r in reports] == [
        ("old", 3, 1)
    ]
    assert len(events) == 1
    assert store.streams == {"old:tasks:coder": (3, 1), "demo:tasks:coder": (0, 0)}


@verifies("COM-1288")
def test_report_orphaned_streams_no_event_without_old_streams(tmp_path, monkeypatch):
    """"""
    from src.config.project_identity import report_orphaned_streams

    events = _capture(monkeypatch)
    assert report_orphaned_streams(tmp_path, "demo", _QueueStore({})) == []
    assert (
        report_orphaned_streams(
            tmp_path, "demo", _QueueStore({"demo:tasks:coder": (2, 1)})
        )
        == []
    )
    assert events == []


@verifies("COM-1288")
def test_orphaned_streams_journaled_once_over_100_starts(tmp_path, monkeypatch):
    """"""
    from src.config.project_identity import ensure_project_identity

    events = _capture(monkeypatch)
    home = tmp_path / "h"
    orph = lambda: [x for x in events if x[0] == "queue/orphaned-streams"]  # noqa: E731
    store = _QueueStore({"old:tasks:coder": (3, 1)})
    for _ in range(100):
        ensure_project_identity(tmp_path, home_dir=home, store=store)
    assert len(orph()) == 1
    store.streams["old:tasks:coder"] = (4, 1)
    ensure_project_identity(tmp_path, home_dir=home, store=store)
    assert len(orph()) == 2
    assert orph()[1][1]["entries"] == 4
    store.streams["old:tasks:coder"] = (4, 0)
    ensure_project_identity(tmp_path, home_dir=home, store=store)
    assert len(orph()) == 3


@verifies("COM-1288")
def test_orphaned_streams_agent_process_start_journals_nothing(tmp_path, monkeypatch):
    """"""
    from src.config.project_identity import ensure_project_identity

    events = _capture(monkeypatch)
    tmp_path = tmp_path / "uninitialized"
    tmp_path.mkdir()
    ensure_project_identity(tmp_path, home_dir=tmp_path / "h")
    assert [e for e, _ in events] == ["project/identity_created"]


def test_identity_conflict_registry_unchanged(tmp_path, monkeypatch):
    import json

    import pytest

    from src.config import project_identity as pi
    from src.config.project_registry import register_project

    events = []
    monkeypatch.setattr(
        "src.tracing.emit_op_event",
        lambda ev, *a, **k: None if str(ev).startswith("op/") else events.append(ev),
    )
    home, other, proj = tmp_path / "home", tmp_path / "o", tmp_path / "p"
    other.mkdir()
    proj.mkdir()
    (proj / "project.yaml").write_text("key: se\n")
    register_project(home, "se", other, home=True)
    before = (home / "projects.json").read_text()
    with pytest.raises(ValueError, match="se"):
        pi.ensure_project_identity(proj, home_dir=home)
    assert (home / "projects.json").read_text() == before
    assert json.loads(before)["se"]["path"] == str(other.resolve())
    assert events == ["project/identity_conflict"]


def test_new_identity_free_key(tmp_path, monkeypatch):
    import json

    import yaml

    from src.config import project_identity as pi
    from src.config.project_registry import register_project

    monkeypatch.setattr("src.tracing.emit_op_event", lambda *a, **k: None)
    home, other, proj = tmp_path / "home", tmp_path / "o", tmp_path / "p"
    other.mkdir()
    proj.mkdir()
    register_project(home, "se", other, home=True)
    assert pi.ensure_project_identity(proj, home_dir=home) is True
    key = yaml.safe_load((proj / "project.yaml").read_text())["key"]
    assert key != "se"
    reg = json.loads((home / "projects.json").read_text())
    assert reg["se"]["path"] == str(other.resolve())
    assert reg[key]["path"] == str(proj.resolve())


def test_copy_start_registry_unchanged(tmp_path, monkeypatch):
    from src.config import project_identity as pi
    from src.config.project_registry import register_project

    monkeypatch.setattr("src.tracing.emit_op_event", lambda *a, **k: None)
    home, other = tmp_path / "home", tmp_path / "o"
    other.mkdir()
    monkeypatch.setenv("SPEC_EDITOR_HOME", str(home))
    register_project(home, "se", other, home=True)
    before = (home / "projects.json").read_text()
    for name, with_yaml in (("c1", True), ("c2", False)):
        copy = tmp_path / "candidate" / name
        copy.mkdir(parents=True)
        if with_yaml:
            (copy / "project.yaml").write_text("key: se\n")
        pi.ensure_project_identity(copy)
        assert (copy / "project.yaml").is_file()
        assert (home / "projects.json").read_text() == before


@verifies("COM-1422", note="a record with ports but no path is not a conflict.")
def test_ports_only_record_server_start_end_to_end(tmp_path, monkeypatch):
    """"""
    import json

    from src.config import project_identity as pi
    from src.config.project_registry import allocate_project_ports

    monkeypatch.setattr("src.tracing.emit_op_event", lambda *a, **k: None)
    home, proj = tmp_path / "home", tmp_path / "p"
    proj.mkdir()
    (proj / "project.yaml").write_text("key: se\n")
    allocate_project_ports(home, "se")
    ports = json.loads((home / "projects.json").read_text())["se"].get("ports")
    assert pi.ensure_project_identity(proj, home_dir=home) is False
    record = json.loads((home / "projects.json").read_text())["se"]
    assert record["path"] == str(proj.resolve())
    assert record.get("ports") == ports


@pytest.mark.parametrize("code_path", ["src/main.py", "main.py", "lib/app.js"])
@verifies("COM-2253")
def test_init_preserves_existing(tmp_path, monkeypatch, code_path):
    """"""
    from click.testing import CliRunner

    from src.cli.commands_init import init
    from src.hooks import SpecEditorPlugin

    project = tmp_path / "app"
    code = project / code_path
    code.parent.mkdir(parents=True)
    code.write_bytes(b"# existing application\n")
    skills = project / "skills"
    (skills / "coding").mkdir(parents=True)
    (skills / "coding" / "SKILL.md").write_bytes(b"# My coding skill\n")
    (skills / "private.txt").write_bytes(b"owner data\x00\xff")
    (project / ".gitignore").write_text("owner-ignore\n")
    before = {
        path.relative_to(project): (path.read_bytes(), path.stat().st_ino)
        for path in project.rglob("*")
        if path.is_file()
    }
    original_entries = {path.name for path in project.iterdir()}
    skill_entries = {path.relative_to(skills) for path in skills.rglob("*")}

    def forbidden(*args, **kwargs):
        pytest.fail("init must not delete content or scaffold an existing application")

    monkeypatch.setattr("src.cli.commands_init.shutil.rmtree", forbidden)
    monkeypatch.setattr("src.cli.commands_init._init_git_repo", forbidden)
    plugin = SpecEditorPlugin()
    monkeypatch.setattr(plugin, "on_init_project", forbidden)
    monkeypatch.setattr(
        "src.hooks.get_plugins",
        lambda: [plugin],
    )
    result = CliRunner().invoke(
        init,
        ["-p", str(project), "--non-interactive", "-m", "lean", "--with-example"],
    )
    assert result.exit_code == 0, result.output
    assert f"Name clash: {skills}" in result.output
    assert "keeping existing content" in result.output
    for relative, (content, inode) in before.items():
        if str(relative) == ".gitignore":
            assert (project / relative).read_bytes().startswith(content)
        else:
            assert (project / relative).read_bytes() == content
        assert (project / relative).stat().st_ino == inode
    assert {path.relative_to(skills) for path in skills.rglob("*")} == skill_entries
    created_entries = {path.name for path in project.iterdir()} - original_entries
    assert created_entries <= {
        "aspects",
        "skills",
        "config",
        "runtime",
        "journal",
        "methodology.yaml",
        "agents.yaml",
        "local.yaml",
        "project.yaml",
        "agents.composed.yaml",
        ".spec-editor",
    }
    assert {"aspects", "config", "methodology.yaml", "local.yaml"} <= created_entries
    assert not (project / "tests").exists()
    assert not (project / "source").exists()
    assert not (project / "src" / "ports").exists()
    assert not (project / "src" / "adapters").exists()
    assert not (project / "src" / "domain").exists()


@pytest.mark.parametrize("skills_kind", ["file", "directory", "symlink"])
@verifies("COM-2253")
def test_init_preserves_existing_skills_clashes(tmp_path, monkeypatch, skills_kind):
    """"""
    from click.testing import CliRunner

    from src.cli.commands_init import init

    project = tmp_path / "app"
    project.mkdir()
    (project / "main.py").write_text("print('hello')\n")
    skills = project / "skills"
    if skills_kind == "file":
        skills.write_bytes(b"this is a file, not the catalog\n")
    else:
        catalog = tmp_path / "own-skills" if skills_kind == "symlink" else skills
        catalog.mkdir()
        (catalog / "SKILL.md").write_text("# Owner skill\n")
        if skills_kind == "symlink":
            skills.symlink_to(catalog, target_is_directory=True)
    inode = skills.lstat().st_ino
    contents = (
        skills.read_bytes()
        if skills_kind == "file"
        else (skills / "SKILL.md").read_bytes()
    )
    result = CliRunner().invoke(
        init, ["-p", str(project), "--non-interactive", "-m", "lean"]
    )
    assert result.exit_code == 0, result.output
    assert f"Name clash: {skills}" in result.output
    assert skills.lstat().st_ino == inode
    assert (
        skills.read_bytes()
        if skills_kind == "file"
        else (skills / "SKILL.md").read_bytes()
    ) == contents


@pytest.mark.parametrize("interactive", [False, True])
@verifies("COM-2253")
def test_init_preserves_existing_settings_and_model(tmp_path, monkeypatch, interactive):
    """"""
    from click.testing import CliRunner

    from src.cli.commands_init import _BUILTIN_METHODOLOGIES, init

    project = tmp_path / "app"
    project.mkdir()
    (project / "main.py").write_text("print('hello')\n")
    # A kept registry must be valid (COM-2785); it allows the reengineer route.
    registry = yaml.safe_load(
        (_BUILTIN_METHODOLOGIES.parent / "llm.models.example.yaml").read_text(
            encoding="utf-8"
        )
    )
    for record in registry["models"]:
        record["allowed_roles"] = ["reengineer"]
    files = {
        "methodology.yaml": SAMPLE_METHODOLOGY_PATH.read_bytes(),
        "agents.yaml": (
            b"# Owner agents\nversion: 2\nagents:\n"
            b"  owner: {name: Owner, role: analyst, skills: [system_analyst]}\n"
        ),
        "local.yaml": b"# Owner settings\nreport_errors: false\n",
        "project.yaml": b"key: app\nname: Owner project\nid: owner-id\n",
        "config/llm.models.yaml": (
            "# Owner models\n" + yaml.safe_dump(registry)
        ).encode(),
        "agents.composed.yaml": b"# Owner roles\nroles: {}\n",
        ".env": b"OWNER_SECRET=keep-me\n",
        ".gitignore": b"owner-ignore\n",
        "aspects/modules/owner.md": b"# Owner model\n",
        "source/readme.md": b"# Owner requirements\n",
        "journal/owner.jsonl": b"owner journal\n",
        "runtime/owner.txt": b"owner runtime\n",
    }
    for relative, contents in files.items():
        target = project / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(contents)
    before = {path.relative_to(project) for path in project.rglob("*")}
    if interactive:

        def answer(prompt, **kwargs):
            return {"Provider": "openai", "API key": "new-key"}.get(
                prompt.strip(), kwargs.get("default")
            )

        monkeypatch.setattr("click.prompt", answer)
        monkeypatch.setattr("click.confirm", lambda *args, **kwargs: False)
    args = ["-p", str(project), "-m", "lean", "--with-example"]
    if not interactive:
        args.append("--non-interactive")
    result = CliRunner().invoke(
        init,
        args,
        input="\n" if interactive else "",
    )
    assert result.exit_code == 0, result.output
    for relative, contents in files.items():
        if relative == ".gitignore":
            assert (project / relative).read_bytes().startswith(contents)
        elif relative == "agents.yaml":
            data = yaml.safe_load((project / relative).read_text(encoding="utf-8"))
            assert data["agents"]["owner"] == {
                "name": "Owner",
                "role": "analyst",
                "skills": ["system_analyst"],
            }
            assert "reengineer" in data["agents"]
        elif relative == "local.yaml":
            data = yaml.safe_load((project / relative).read_text(encoding="utf-8"))
            assert data["report_errors"] is False
            assert "reengineer" in data["roles"]
        else:
            assert (project / relative).read_bytes() == contents
    for name in (
        "methodology.yaml",
        "local.yaml",
        "project.yaml",
        "config/llm.models.yaml",
    ):
        assert f"Name clash: {project / name}" in result.output
    assert "Added missing agents to agents.yaml" in result.output
    if interactive:
        assert f"Name clash: {project / '.env'}" in result.output
    # Re-init may supply a missing catalog, but it must not seed or migrate the model.
    added = {path.relative_to(project) for path in project.rglob("*")} - before
    assert all(path.parts[0] in {"skills", "runtime"} for path in added), sorted(
        map(str, added)
    )


def _init_in(project, monkeypatch):
    from click.testing import CliRunner

    from src.cli.commands_init import init

    monkeypatch.setattr("src.cli.commands_init._init_git_repo", lambda path: None)
    result = CliRunner().invoke(
        init, ["-p", str(project), "--non-interactive", "-m", "lean"]
    )
    assert result.exit_code == 0, result.output
    return result


@verifies("COM-2653")
def test_init_reinit_writes_v2_agents(tmp_path, monkeypatch):
    """"""
    from src.agents.registry import AgentRegistry

    project = tmp_path / "app"
    project.mkdir()
    # An earlier setup: a methodology without roles (version 1.0), no agents.yaml.
    methodology = project / "methodology.yaml"
    methodology.write_text(
        "name: waterfall\nversion: '1.0'\nrelationship_types: []\naspects: []\n",
        encoding="utf-8",
    )
    before = methodology.read_bytes()
    _init_in(project, monkeypatch)
    data = yaml.safe_load((project / "agents.yaml").read_text(encoding="utf-8"))
    assert data["version"] == 2
    assert "llm_profiles" in data
    assert data["agents"]["reengineer"]["skills"] == ["reengineer"]
    AgentRegistry.load(project)
    assert methodology.read_bytes() == before


@pytest.mark.parametrize("schema", ["unversioned", "v1", "malformed"])
@verifies("COM-2653", "REQ-010")
def test_init_backs_up_old_agents(tmp_path, monkeypatch, schema):
    """An old-schema agents.yaml is moved to a dated backup, not parsed."""
    from src.agents.registry import AgentRegistry

    project = tmp_path / "app"
    project.mkdir()
    old = {
        "agents": {
            "agent_1": {"provider": "openai", "model": "gpt-x", "temperature": 0.7},
            "agent_2": {"provider": "openai", "model": "gpt-y", "temperature": 0.7},
            "orchestrator": {
                "provider": "openai",
                "model": "gpt-x",
                "temperature": 0.3,
            },
        },
        "max_rounds": 20,
        "max_time_minutes": 30,
    }
    agents = project / "agents.yaml"
    if schema == "v1":
        old["version"] = 1
    old_text = yaml.safe_dump(old)
    if schema == "malformed":
        old_text += "unparseable: [\n"
    agents.write_text(old_text, encoding="utf-8")
    safe_load = yaml.safe_load

    def refuse_old_parse(stream):
        assert stream != old_text, "init must not parse an old agents.yaml"
        return safe_load(stream)

    monkeypatch.setattr(yaml, "safe_load", refuse_old_parse)
    result = _init_in(project, monkeypatch)
    data = yaml.safe_load(agents.read_text(encoding="utf-8"))
    assert data["version"] == 2
    chains = {k: v["chain"][0] for k, v in data["llm_profiles"].items()}
    assert chains["reasoning"]["model"] != "gpt-x"
    assert chains["chat"]["model"] != "gpt-y"
    (backup,) = project.glob("agents.yaml.*.bak")
    assert re.fullmatch(r"agents\.yaml\.\d{8}\.bak", backup.name)
    assert backup.read_bytes() == old_text.encode("utf-8")
    assert backup.name in result.output
    assert "new v2 agents.yaml" in result.output
    AgentRegistry.load(project)


@verifies("COM-2653")
def test_init_preserves_existing_partial_identity(tmp_path):
    """"""
    from click.testing import CliRunner

    from src.cli.commands_init import init

    project = tmp_path / "app"
    project.mkdir()
    (project / "main.py").write_text("print('hello')\n")
    identity = project / "project.yaml"
    identity.write_bytes(b"# Owner identity, deliberately without an id\nkey: app\n")
    before = identity.read_bytes()
    result = CliRunner().invoke(
        init, ["-p", str(project), "--non-interactive", "-m", "lean"]
    )
    assert result.exit_code == 0, result.output
    assert identity.read_bytes() == before
    assert f"Name clash: {identity}" in result.output


@verifies("COM-2253")
def test_init_preserves_existing_dry_run_and_empty_project(tmp_path, monkeypatch):
    """"""
    from click.testing import CliRunner

    from src.cli.commands_init import init

    project = tmp_path / "new-app"
    runner = CliRunner()
    result = runner.invoke(init, ["-p", str(project), "--non-interactive", "--dry-run"])
    assert result.exit_code == 0, result.output
    assert not project.exists()
    # Git behavior is outside this check; do not create a commit in the test.
    monkeypatch.setattr("src.cli.commands_init._init_git_repo", lambda path: None)
    result = runner.invoke(
        init,
        ["-p", str(project), "--non-interactive", "-m", "lean", "--with-example"],
    )
    assert result.exit_code == 0, result.output
    assert (project / "aspects").is_dir()
    assert (project / "tests").is_dir()
    assert (project / "source" / "readme.md").is_file()
    assert (project / "skills").is_dir()
    assert (project / "config" / "llm.models.yaml").is_file()


@verifies("COM-2255", note="right after init: no open question, no owner-lane element.")
def test_init_fresh_project_quiet(tmp_path, monkeypatch):
    """"""
    from click.testing import CliRunner

    from src.cli.commands_init import init
    from src.mcp.journal_tools import delivery_board, inbox
    from src.storage.filesystem import shared_storage

    monkeypatch.setattr("src.cli.commands_init._init_git_repo", lambda path: None)
    project = tmp_path / "fresh"
    result = CliRunner().invoke(
        init, ["-p", str(project), "--non-interactive", "-m", "lean"]
    )
    assert result.exit_code == 0, result.output

    feed = inbox(project)
    assert feed["open_count_team"] == 0
    assert feed["open_count_owner"] == 0
    unfinished = [
        e.id
        for e in shared_storage(project).list_all()
        if e.element_type == "kpi" and str(e.status).lower().endswith("draft")
    ]
    assert unfinished == []
    board = delivery_board(project, plugin=False)
    owner = next((lane for lane in board["lanes"] if lane.get("lane") == "owner"), {})
    waiting = [
        row
        for row in owner.get("rows", owner.get("items", []))
        if (row.get("where_now") or {}).get("state") == "question"
    ]
    assert waiting == []


@pytest.mark.parametrize(
    ("existing_repo", "original"),
    [
        pytest.param(False, None, id="empty-directory"),
        pytest.param(True, None, id="existing-repo-without-ignore"),
        pytest.param(True, b"# mine\nowner-ignore\nruntime/", id="no-final-newline"),
        pytest.param(True, b"# mine\r\nowner-ignore\r\nruntime/\r\n", id="crlf"),
    ],
)
@verifies("COM-2257.write_ignore_rules")
def test_init_ignore_covers_runtime_files(
    tmp_path, monkeypatch, existing_repo, original
):
    """"""
    import subprocess

    from click.testing import CliRunner

    from src.cli.commands_init import init
    from src.config.project_runtime_paths import PROJECT_RUNTIME_PATHS

    project = tmp_path / "app"
    if existing_repo:
        project.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=project, check=True)
        if original is not None:
            (project / ".gitignore").write_bytes(original)
        (project / "main.py").write_text("print()\n")
    monkeypatch.setattr("src.hooks.get_plugins", lambda: [])
    runner = CliRunner()
    args = ["-p", str(project), "--non-interactive", "-m", "lean"]
    result = runner.invoke(init, args)
    assert result.exit_code == 0, result.output
    required = {
        ".blue-revisions/",
        "delivery/",
        "questions.jsonl",
        "questions.jsonl.lock",
        "questions.counter",
    }
    assert required <= set(PROJECT_RUNTIME_PATHS)
    runtime_files = []
    for rule in PROJECT_RUNTIME_PATHS:
        name = rule.strip("/").replace("*", "123")
        target = project / name
        if rule.endswith("/"):
            target.mkdir(exist_ok=True)
            target = target / "x"
        if not target.exists():
            target.write_text("x")
        runtime_files.append(target.relative_to(project).as_posix())
    status = subprocess.run(
        ["git", "status", "--porcelain", "-uall"],
        cwd=project, capture_output=True, text=True, check=True,
    ).stdout  # fmt: skip
    for name in runtime_files:
        assert name not in status, status
    ignore = project / ".gitignore"
    before = ignore.read_bytes()
    if original is not None:
        assert before.startswith(original)
    lines = before.decode().splitlines()
    assert set(PROJECT_RUNTIME_PATHS) <= set(lines)
    assert len(lines) == len(set(lines))
    result = runner.invoke(init, args)
    assert result.exit_code == 0, result.output
    assert ignore.read_bytes() == before


def _ignored_by_init(tmp_path, names):
    """Names that a git repo with only init's ignore rules reports as ignored."""
    import subprocess

    from src.cli.commands_init import _write_ignore_rules

    repo = tmp_path / "repo"
    repo.mkdir(parents=True)
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    _write_ignore_rules(repo)
    return {
        name
        for name in names
        if subprocess.run(
            ["git", "check-ignore", "-q", name], cwd=repo, capture_output=True
        ).returncode
        == 0
    }


@verifies("COM-2257.write_ignore_rules")
def test_init_ignore_covers_root_files(tmp_path):
    """"""
    names = [
        ".blue-revisions/x", "delivery/x", "questions.jsonl", "questions.jsonl.lock",
        "questions.counter", "duty_classes.json", "provider_outages.json",
        "standing_decisions.jsonl",
    ]  # fmt: skip
    assert _ignored_by_init(tmp_path, names) == set(names)


@verifies("COM-2262.check_root_writes_covered")
def test_root_writes_are_ignored(tmp_path):
    """"""
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    sources = [
        root / "src/agents/operator_on_duty.py",
        root / "src/agents/questions.py",
    ]
    pattern = re.compile(
        r'(?:project_path\)?\s*/\s*|[A-Z_]+_FILE\s*=\s*)"([\w.-]+\.(?:json|jsonl|lock|counter))"'
    )

    def check_sources(work_dir: Path, files: list[Path]) -> set[str]:
        names = {m for src in files for m in pattern.findall(src.read_text("utf-8"))}
        uncovered = sorted(names - _ignored_by_init(work_dir, names))
        assert not uncovered, (
            f"root writes not covered by init ignore rules: {uncovered}"
        )
        return names

    names = check_sources(tmp_path / "tree", sources)
    assert {"duty_classes.json", "standing_decisions.jsonl"} <= names

    fixture = tmp_path / "fixture_writer.py"
    fixture.write_text('UNCOVERED_FILE = "uncovered_runtime.json"\n', encoding="utf-8")
    with pytest.raises(AssertionError, match="uncovered_runtime.json"):
        check_sources(tmp_path / "fixture", [fixture])


@verifies("COM-2267", note="a reengineer run with no written element is refused.")
def test_init_headless_reengineer_writes_zero_elements_fails(tmp_path, monkeypatch):
    """"""
    import pytest

    from src.providers import factory
    from src.providers.mcp_access import REENGINEER_TOOLS

    assert {"write_element", "write_elements", "get_project_info"} <= set(
        REENGINEER_TOOLS
    )
    events = []
    monkeypatch.setattr(
        "src.tracing.emit_op_event", lambda *a, **k: events.append(a[0])
    )
    with pytest.raises(factory.ReengineerWroteNothingError):
        factory.grant_headless_role_access(
            tmp_path, "reengineer", elements_written=0, task_id="T-1"
        )
    assert events == ["incident/reengineer-no-elements"]


@pytest.mark.parametrize("interactive", [False, True])
@verifies(
    "COM-1282",
    note="#AC-2 -- init asks, writes and prints nothing about error reporting.",
)
def test_init_no_error_reporting(tmp_path, monkeypatch, interactive):
    """"""
    from click.testing import CliRunner

    from src.cli.commands_init import init

    project = tmp_path / "app"
    project.mkdir()
    (project / "main.py").write_text("print('hello')\n")
    asked = []

    def answer(prompt, **kwargs):
        asked.append(prompt)
        return {"Provider": "openai", "API key": "k"}.get(
            prompt.strip(), kwargs.get("default")
        )

    def confirm(prompt, **kwargs):
        asked.append(prompt)
        return False

    monkeypatch.setattr("click.prompt", answer)
    monkeypatch.setattr("click.confirm", confirm)
    args = ["-p", str(project), "-m", "lean"]
    if not interactive:
        args.append("--non-interactive")
    result = CliRunner().invoke(init, args, input="\n" if interactive else "")
    assert result.exit_code == 0, result.output
    for text in [result.output, *asked]:
        low = text.lower()
        assert "error report" not in low and "report_errors" not in low, text
        assert "stack trace" not in low and "stack-trace" not in low, text
    settings = yaml.safe_load((project / "local.yaml").read_text()) or {}
    assert "report_errors" not in settings


@verifies(
    "COM-194", note="@implements COM-2267 -- API profiles retain the factory account."
)
def test_profile_agent_uses_factory_pool_account(tmp_path, monkeypatch):
    """"""
    from src.agents.registry import AgentRegistry
    from src.providers import create_provider_for_agent
    from src.providers.factory import ProviderDecision
    from src.providers.fake_provider import FakeEchoProvider

    registry = AgentRegistry.from_dict(
        {
            "version": 2,
            "llm_profiles": {
                "chat": {"chain": [{"provider": "fake", "model": "profile-model"}]}
            },
            "agents": {"reengineer": {"role": "reengineer", "llm_profile": "chat"}},
        }
    )
    decision = ProviderDecision(
        role="reengineer",
        provider="openai",
        model="selected-model",
        provider_model="openai/selected-model",
        effort="low",
        account_id="api-account",
    )
    monkeypatch.setattr(
        "src.providers.factory.decide_provider_if_routed", lambda *a, **kw: decision
    )
    built = []

    def build(config, **kwargs):
        built.append((config.model, kwargs["project_path"]))
        return FakeEchoProvider(config.model)

    monkeypatch.setattr("src.config.settings.create_provider", build)
    provider = create_provider_for_agent(tmp_path, "reengineer", registry=registry)
    assert provider.account_id == "api-account"
    assert built == [("openai/selected-model", tmp_path)]


@verifies("COM-2267", note="stdio writes use session identity in a strict registry.")
def test_headless_role_project_scope_without_path(tmp_path, monkeypatch):
    """"""
    import json

    from src.agents.tools import _guard_write_identity, build_all_handlers
    from src.config._data_path import data_path
    from src.config.methodology import load_methodology
    from src.mcp.server import MCPHandler
    from src.storage.filesystem import shared_storage

    identity = load_project_identity(tmp_path)
    storage = shared_storage(tmp_path)
    method = load_methodology(SAMPLE_METHODOLOGY_PATH)
    handlers = build_all_handlers(storage, method)
    monkeypatch.setattr(MCPHandler, "_get_state", lambda *a: {"handlers": handlers})
    server = MCPHandler(project_path=tmp_path, project_key=identity.key)
    monkeypatch.setattr(server, "_registry_is_strict", lambda: True)
    monkeypatch.setenv("SPEC_EDITOR_MCP_PROJECT_KEY", identity.key)
    monkeypatch.setenv("SPEC_EDITOR_MCP_ROLE", "reengineer")
    assert _guard_write_identity(storage, identity.key, None) is None
    assert server.guard_write_project("write_element", identity.key, None) is None
    for key, path in (("foreign", None), (identity.key, str(tmp_path / "foreign"))):
        assert _guard_write_identity(storage, key, path)["error"] == "project/mismatch"
        assert (
            server.guard_write_project("write_element", key, path)["error"]
            == "project/mismatch"
        )
    response = server.handle_request(
        "tools/call",
        {
            "name": "write_element",
            "arguments": {
                "id": "MOD-901",
                "intent": "create",
                "aspect": "modules",
                "element_type": "module",
                "title": "Source module",
                "status": "confirmed",
                "provenance_source": "main.py:1",
                "project_key": "foreign",
                "project_path": str(tmp_path / "foreign"),
            },
        },
    )
    assert not response.get("isError"), response
    assert json.loads(response["content"][0]["text"])["status"] == "ok", response
    assert storage.read_element("MOD-901").title == "Source module"


@verifies("COM-2267", note="profile switches preserve actual call identity.")
async def test_run_identity_model_account(tmp_path):
    """"""
    from src.agents.registry import LLMRoute, SuspensionPolicy
    from src.config._data_path import data_path
    from src.journal.reader import JournalReader
    from src.llm.gateway import LlmGateway
    from src.providers.base import LLMResponse, Message
    from src.providers.fake_provider import FakeEchoProvider
    from src.providers.profiles import ProfileProvider
    from src.tracing import drain_op_events

    registry = yaml.safe_load(data_path("llm.models.example.yaml").read_text())
    for record in registry["models"]:
        record["id"] = record["model"]
    (tmp_path / "config").mkdir()
    (tmp_path / "config/llm.models.yaml").write_text(yaml.safe_dump(registry))

    class AccountProvider(FakeEchoProvider):
        provider_key = "claude-code"

        def __init__(self, model, account, fail=False):
            super().__init__(model=model)
            self.account_id, self.fail = account, fail

        async def complete(self, *args, **kwargs):
            if self.fail:
                self.fail = False
                raise RuntimeError("route temporarily unavailable")
            return LLMResponse(content="ok")

    profile = ProfileProvider(
        "chat",
        [
            (
                LLMRoute(provider="claude-code", model="sonnet"),
                AccountProvider("sonnet", "acct-1", True),
            ),
            (
                LLMRoute(provider="claude-code", model="opus"),
                AccountProvider("opus", "acct-2"),
            ),
        ],
        SuspensionPolicy(enabled=False),
        None,
        tmp_path,
    )
    gateway = LlmGateway(project_path=tmp_path)
    with gateway.run("reengineer", provider=profile) as run:
        for _ in range(2):
            await run.complete([Message(role="user", content="Document code")])
    recorder = gateway.recorder
    lines = recorder.read_run("reengineer", run.run_id)
    assert [(line["model"], line["account"]) for line in lines] == [
        ("opus", "acct-2"),
        ("sonnet", "acct-1"),
    ]
    summary = recorder.run_summary("reengineer", run.run_id)
    assert (summary["model"], summary["account"]) == ("sonnet", "acct-1")
    drain_op_events()
    calls = list(JournalReader(tmp_path).iter_events(kinds=["llm/call-finished"]))
    assert [(call.payload["model"], call.payload["account_id"]) for call in calls] == [
        (line["model"], line["account"]) for line in lines
    ]


@pytest.mark.parametrize("name", ["waterfall.yaml", "waterfall-ru.yaml"])
@verifies(
    "COM-2297", note="module implements and screen interacts_with reach api_endpoint."
)
def test_methodology_api_endpoint_links(name):
    """"""
    from src.config.methodology import (
        MethodologyManager,
        get_aspect,
        get_relationship_type,
        load_methodology,
    )

    wf_path = MethodologyManager().find(name.removesuffix(".yaml"))
    if wf_path is None:
        pytest.skip(f"{name} methodology pack not installed")
    methodology = load_methodology(wf_path)
    endpoint = get_aspect(methodology, "implementation")
    assert "api_endpoint" in {t.name for t in endpoint.element_types}
    assert "screen" in {
        t.name for t in get_aspect(methodology, "user_interface").element_types
    }
    for rel, source in (
        ("implements", "modules"),
        ("interacts_with", "user_interface"),
    ):
        rt = get_relationship_type(methodology, rel)
        assert source in rt.source_aspects and "implementation" in rt.target_aspects
    assert (
        "data_entities"
        not in get_relationship_type(methodology, "implements").target_aspects
    )


@verifies(
    "COM-1282", note="#AC-5 -- init's local.yaml passes the release check unedited."
)
def test_init_local_yaml_release_check(tmp_path, monkeypatch):
    """"""
    from click.testing import CliRunner

    from src.cli.commands import cli
    from src.config.release_config_check import config_refusals
    from tests.registry_stub import register_engine

    register_engine(monkeypatch, tmp_path, "t", tmp_path)
    r = CliRunner().invoke(
        cli, ["init", "-p", str(tmp_path), "--non-interactive"], input=""
    )
    assert r.exit_code == 0, r.output
    assert config_refusals(tmp_path) == []


def test_identity_helpers_silent():
    """1000 calls of both helpers emit no operation event (SRC-BUG-1717)."""
    import tempfile

    from src import tracing

    assert not load_project_identity.__emits_op_events__
    assert not validate_project_key.__emits_op_events__
    emitted = []
    real = tracing.emit_op_event
    tracing.emit_op_event = lambda *a, **k: emitted.append((a, k))
    try:
        with tempfile.TemporaryDirectory() as tmp:
            proj = _project(Path(tmp) / "proj")
            for _ in range(1000):
                load_project_identity(proj)
                validate_project_key("demo")
    finally:
        tracing.emit_op_event = real
    own = [e for e in emitted if str(e[1].get("address", "")).startswith("MOD-005.")]
    assert own == []


def test_validate_project_key(tmp_path):
    """COM-1241#AC-7: MOD-005.validate_project_key rejects `analyze-source` as a key."""
    with pytest.raises(ValueError, match="reserved word"):
        validate_project_key("analyze-source")
    proj = _project(tmp_path / "proj", key="analyze-source")
    with pytest.raises(ValueError, match="reserved word"):
        load_project_identity(proj)
    assert validate_project_key("analyze-sources") == "analyze-sources"


def test_moved_folder(tmp_path):
    """COM-1241#AC-8: after a folder move, MOD-005.load_project_identity returns
    the same key, id and statistics identifier."""
    old = _project(tmp_path / "old" / "app", key="demo")
    before = load_project_identity(old)
    assert before.key == "demo" and before.id
    new = tmp_path / "new" / "renamed"
    new.parent.mkdir()
    old.rename(new)
    assert not old.exists()
    after = load_project_identity(new)
    assert after.key == before.key == "demo"
    assert after.id == before.id
    assert after.statistics_id == before.statistics_id


@pytest.mark.parametrize(
    "roles",
    [None, {}, ["analyst"], {"analyst": {"llm": {"model": "owner-model"}}}],
    ids=["absent", "empty", "old", "partial"],
)
@verifies("COM-2653")
def test_init_fills_empty_roles(tmp_path, monkeypatch, roles):
    """An empty roles block in local.yaml gets init's roles; the rest stays."""
    project = tmp_path / "app"
    project.mkdir()
    settings = {"report_errors": False}
    if roles is not None:
        settings["roles"] = roles
    (project / "local.yaml").write_text(yaml.safe_dump(settings), encoding="utf-8")
    result = _init_in(project, monkeypatch)
    data = yaml.safe_load((project / "local.yaml").read_text(encoding="utf-8"))
    assert data["report_errors"] is False
    agents = yaml.safe_load((project / "agents.yaml").read_text(encoding="utf-8"))
    assert set(agents["agents"]) <= set(data["roles"])
    assert data["roles"]["reengineer"]["llm"]["effort"] == "high"
    if isinstance(roles, dict):
        assert all(data["roles"][name] == record for name, record in roles.items())
    assert "roles block of local.yaml" in result.output


@pytest.mark.parametrize(
    "agents_state", ["absent", "missing", "empty", "null", "partial", "flow"]
)
@verifies("COM-2653", "COM-2253")
def test_init_reinit_agents_equal_fresh(tmp_path, monkeypatch, agents_state):
    """An old setup gets every fresh agent, preserving user records and files."""
    from src.agents.registry import AgentRegistry

    fresh = tmp_path / "fresh"
    fresh.mkdir()
    _init_in(fresh, monkeypatch)
    full = yaml.safe_load((fresh / "agents.yaml").read_text(encoding="utf-8"))
    assert full["version"] == 2 and len(full["agents"]) > 1

    project = tmp_path / "app"
    project.mkdir()
    methodology = project / "methodology.yaml"
    methodology.write_text(
        "name: waterfall\nversion: '1.0'\nrelationship_types: []\naspects: []\n",
        encoding="utf-8",
    )
    (project / "aspects").mkdir()
    (project / "runtime").mkdir()
    runtime = project / "runtime" / "owner-state.txt"
    runtime.write_bytes(b"existing runtime\n")
    preserved = {p: p.read_bytes() for p in (methodology, runtime)}
    (project / "local.yaml").write_text("roles: {}\n", encoding="utf-8")
    first = next(iter(full["agents"]))
    kept = {**full["agents"][first], "name": "Changed by the user"}
    if agents_state != "absent":
        partial = {**full, "agents": {first: kept}}
        if agents_state == "missing":
            del partial["agents"]
        elif agents_state in {"empty", "null"}:
            partial["agents"] = {} if agents_state == "empty" else None
        (project / "agents.yaml").write_text(
            yaml.dump(partial, default_flow_style=agents_state == "flow"),
            encoding="utf-8",
        )
    _init_in(project, monkeypatch)
    after = yaml.safe_load((project / "agents.yaml").read_text(encoding="utf-8"))
    assert set(after["agents"]) == set(full["agents"])
    assert after["version"] == 2 and after["llm_profiles"] == full["llm_profiles"]
    expected = {**full["agents"]}
    if agents_state in {"partial", "flow"}:
        expected[first] = kept
    assert after["agents"] == expected
    assert AgentRegistry.load(project).config.source == "v2"
    assert all(path.read_bytes() == content for path, content in preserved.items())
    assert list((project / "aspects").iterdir()) == []


@verifies(
    "COM-2744.guard_reengineer_methodology",
    "COM-2744",
    note="init over a methodology; the core foreground run uses the same guard.",
)
def test_init_adds_screen_field_types(tmp_path, monkeypatch):
    """
    without the screen and field types offers the upgrade; the interactive answer adds
    them and every existing element keeps its type and id; the reengineer task is then
    pushed and an engine sweep runs with no refusal."""
    import yaml
    from click.testing import CliRunner

    from src.cli.commands import cli
    from src.config._data_path import data_path
    from src.config.methodology import load_methodology, missing_reengineer_types
    from src.extensions.symbols import plugin_symbol
    from src.journal.reader import JournalReader
    from src.mcp.system_tools import handle_system_command
    from src.storage.filesystem import FilesystemStorage
    from src.tracing import drain_op_events

    project = tmp_path / "app"
    project.mkdir()
    from src.config.methodology import MethodologyManager

    wf_path = MethodologyManager().find("waterfall")
    if wf_path is None:
        pytest.skip("waterfall methodology pack not installed")
    text = wf_path.read_text(encoding="utf-8")
    lines = text.splitlines(keepends=True)
    root = yaml.compose(text)
    nodes = []
    for aspect in {k.value: v for k, v in root.value}["aspects"].value:
        fields = {k.value: v for k, v in aspect.value}
        wanted = {"user_interface": "screen", "data_entities": "field"}.get(
            fields["name"].value
        )
        for item in fields.get("element_types").value if wanted else ():
            if {k.value: v for k, v in item.value}["name"].value == wanted:
                nodes.append(item)
    assert len(nodes) == 2
    for item in sorted(nodes, key=lambda n: -n.start_mark.line):
        del lines[item.start_mark.line : item.end_mark.line]
    methodology = project / "methodology.yaml"
    # An older methodology does not name the types it lacks anywhere else either.
    removed = ("user_interface.screen", "data_entities.field")
    lines = [line for line in lines if not any(name in line for name in removed)]
    methodology.write_text("".join(lines), encoding="utf-8")
    old = {n for _a, n in missing_reengineer_types(project)}
    assert {"screen", "field"} <= old

    (project / "aspects" / "data_entities").mkdir(parents=True)
    element = project / "aspects" / "data_entities" / "ENT-001.md"
    element.write_text(
        "---\nid: ENT-001\nelement_type: entity\ntitle: Book\n---\nBook\n",
        encoding="utf-8",
    )
    before = element.read_bytes()
    monkeypatch.setattr("src.cli.commands_init._init_git_repo", lambda path: None)

    offered = CliRunner().invoke(
        cli, ["init", "-p", str(project), "--non-interactive", "-m", "lean"]
    )
    assert offered.exit_code == 0, offered.output
    shown = " ".join(offered.output.split())
    assert "user_interface.screen" in shown and "data_entities.field" in shown
    assert "Run: spec-editor methodology upgrade" in shown
    assert "Unchanged: everything methodology.yaml already declares" in shown

    accepted = CliRunner().invoke(
        cli, ["init", "-p", str(project), "-m", "lean"], input="y\n"
    )
    assert "methodology.yaml upgraded." in " ".join(accepted.output.split()), (
        accepted.output
    )
    assert not {"screen", "field"} & {n for _a, n in missing_reengineer_types(project)}
    assert element.read_bytes() == before
    declared = {
        (aspect.name, item.name)
        for aspect in load_methodology(project / "methodology.yaml").aspects
        for item in aspect.element_types
    }
    assert {("user_interface", "screen"), ("data_entities", "field")} <= declared

    from src.cli.commands_agents import agent_runtime_present

    if not agent_runtime_present():
        started = []
        monkeypatch.setattr(
            "src.cli.commands_agents.require_usable_model_pool", lambda *a, **kw: None
        )
        monkeypatch.setattr(
            "src.cli.commands_agents._reengineer_in_process",
            lambda code, phases, path, as_json, deep, threshold, **_kw: started.append(
                (code, path)
            ),
        )
        run = CliRunner().invoke(cli, ["reengineer", str(project), "-p", str(project)])
        assert run.exit_code == 0, run.output
        assert started == [(str(project), str(project))]
        kept = FilesystemStorage(project).read_element("ENT-001")
        assert (kept.id, kept.element_type) == ("ENT-001", "entity")
        assert element.read_bytes() == before
        return

    # The real entry point pushes the task; only the worker processes and the wait
    # for their result are replaced.
    monkeypatch.setenv("SPEC_EDITOR_QUEUE_URL", f"file://{project / 'tasks'}")
    pushed = []

    def system_command(arguments):
        if arguments["command"] == "worker_start":
            return {"status": "ok"}
        result = handle_system_command(arguments)
        if arguments["command"] == "enqueue_task":
            pushed.append(result)
        return result

    monkeypatch.setattr("src.mcp.system_tools.handle_system_command", system_command)
    monkeypatch.setattr(
        "src.cli.commands_agents.require_usable_model_pool", lambda path: None
    )
    monkeypatch.setattr(
        "src.cli.commands_agents.wait_for_project_mcp", lambda path, bound: ""
    )
    monkeypatch.setattr(
        "src.cli.commands_agents._wait_for_task",
        lambda path, task_id, as_json: {"status": "done", "task_id": task_id},
    )
    run = CliRunner().invoke(cli, ["reengineer", str(project), "-p", str(project)])
    assert run.exit_code == 0, run.output
    assert len(pushed) == 1 and pushed[0].get("task_id"), pushed
    assert list(
        (project / "tasks" / "reengineer").rglob(f"{pushed[0]['task_id']}.json")
    )

    # The sweep is real; it starts no background workers in the test process.
    engine = plugin_symbol("pipeline.engine", "DeliveryEngine")

    async def no_workers(self):
        return None

    monkeypatch.setattr(engine, "_ensure_workers_running", no_workers)
    swept = handle_system_command(
        {"command": "engine_step", "project_path": str(project)}
    )
    assert "fired" in swept, swept
    drain_op_events()
    kinds = [event.kind for event in JournalReader(project).iter_events()]
    assert "task/queued" in kinds, kinds
    assert "reengineer/refused" not in kinds
    kept = FilesystemStorage(project).read_element("ENT-001")
    assert (kept.id, kept.element_type) == ("ENT-001", "entity")


@verifies(
    "COM-2785",
    note="init leaves out the routes the kept llm.models; a core-only start uses the reconciled config too.",
)
def test_init_reconciles_role_routes(tmp_path, monkeypatch):
    """
    disallows, names them, keeps the registry, and reengineer then starts."""
    from click.testing import CliRunner

    from src.cli.commands import cli
    from src.config.release_config_check import config_refusals
    from src.providers.role_llm import load_role_llm_config

    project = tmp_path / "app"
    args = [
        "init",
        "--path",
        str(project),
        "--methodology",
        "lean",
        "--non-interactive",
    ]
    first = CliRunner().invoke(cli, args)
    assert first.exit_code == 0, first.output
    routed = yaml.safe_load((project / "local.yaml").read_text())["roles"]
    disallowed = [
        name
        for name, route in routed.items()
        if route["llm"]["model"] == "subscription-fast"
    ][:4]
    assert len(disallowed) == 3
    registry = project / "config" / "llm.models.yaml"
    data = yaml.safe_load(registry.read_text())
    fast = next(r for r in data["models"] if r["id"] == "subscription-fast")
    fast["allowed_roles"] = [r for r in fast["allowed_roles"] if r not in disallowed]
    registry.write_text(yaml.safe_dump(data, sort_keys=False))
    kept = registry.read_bytes()
    assert config_refusals(project), "the earlier setup must be refused before init"

    result = CliRunner().invoke(cli, args)

    assert result.exit_code == 0, result.output
    marker = "Left out of local.yaml (llm.models does not allow them): "
    reported = [line for line in result.output.splitlines() if marker in line]
    assert len(reported) == 1, result.output
    assert reported[0].split(marker)[1].split(", ") == disallowed
    assert registry.read_bytes() == kept
    roles = yaml.safe_load((project / "local.yaml").read_text())["roles"]
    assert set(roles) == set(routed) - set(disallowed)
    allowed = {r["id"]: r["allowed_roles"] for r in data["models"]}
    assert all(name in allowed[route["llm"]["model"]] for name, route in roles.items())

    from src.cli.commands_agents import agent_runtime_present

    if not agent_runtime_present():
        started = []

        def foreground(code, phases, path, as_json, deep, threshold, **_kwargs):
            assert config_refusals(project) == []
            load_role_llm_config(project).resolve("reengineer", journal=False)
            started.append(path)

        monkeypatch.setattr(
            "src.cli.commands_agents.require_usable_model_pool", lambda *a, **kw: None
        )
        monkeypatch.setattr(
            "src.cli.commands_agents._reengineer_in_process", foreground
        )
        run = CliRunner().invoke(cli, ["reengineer", str(project), "-p", str(project)])
        assert run.exit_code == 0, run.output
        assert started == [str(project)]
        return

    # The real command pushes the task; the worker start runs the real startup
    # configuration check without spawning processes, and no result is awaited.
    from src.mcp.system_tools import handle_system_command

    monkeypatch.setenv("SPEC_EDITOR_QUEUE_URL", f"file://{project / 'tasks'}")
    pushed = []

    def system_command(arguments):
        if arguments["command"] == "worker_start":
            refusals = config_refusals(project)
            if refusals:
                return {"status": "error", "message": "; ".join(refusals)}
            load_role_llm_config(project).resolve("reengineer", journal=False)
            return {"status": "ok"}
        answer = handle_system_command(arguments)
        if arguments["command"] == "enqueue_task":
            pushed.append(answer)
        return answer

    monkeypatch.setattr("src.mcp.system_tools.handle_system_command", system_command)
    monkeypatch.setattr(
        "src.cli.commands_agents.require_usable_model_pool", lambda path: None
    )
    monkeypatch.setattr(
        "src.cli.commands_agents.wait_for_project_mcp", lambda path, bound: ""
    )
    monkeypatch.setattr(
        "src.cli.commands_agents._wait_for_task",
        lambda path, task_id, as_json: {"status": "done", "task_id": task_id},
    )
    run = CliRunner().invoke(cli, ["reengineer", str(project), "-p", str(project)])

    assert run.exit_code == 0, run.output
    assert len(pushed) == 1 and pushed[0].get("task_id"), pushed
    queue = project / "tasks" / "reengineer"
    assert list(queue.rglob(f"{pushed[0]['task_id']}.json"))


@verifies(
    "COM-2786",
    note="shipped skills win, project text stays beside them.; provide shipped data independent of the snapshot.",
)
def test_init_shipped_skills_kept_beside(tmp_path, tmp_path_factory, monkeypatch):
    """"""
    from click.testing import CliRunner

    from src.cli.commands import cli
    from src.config._data_path import data_path

    packaged = tmp_path_factory.mktemp("shipped-data")
    (packaged / "methodologies").symlink_to(
        data_path("methodologies"), target_is_directory=True
    )
    (packaged / "llm.models.example.yaml").write_bytes(
        data_path("llm.models.example.yaml").read_bytes()
    )
    shipped_skill = packaged / "skills" / "example" / "SKILL.md"
    shipped_skill.parent.mkdir(parents=True)
    shipped_skill.write_text("Shipped skill\n", encoding="utf-8")
    monkeypatch.setattr(
        "src.cli.commands_init._BUILTIN_METHODOLOGIES", packaged / "methodologies"
    )

    args = ["init", "--path", str(tmp_path), "--non-interactive"]
    assert CliRunner().invoke(cli, args).exit_code == 0
    skill = next((tmp_path / "skills").glob("*/SKILL.md"))
    shipped = skill.read_text()
    skill.write_text("old project text")
    own = tmp_path / "skills" / "own" / "SKILL.md"
    own.parent.mkdir()
    own.write_text("mine")

    result = CliRunner().invoke(cli, args)

    assert result.exit_code == 0, result.output
    assert skill.read_text() == shipped
    assert skill.with_name("SKILL.md.project").read_text() == "old project text"
    assert own.read_text() == "mine"
    assert f"skills/{skill.parent.name}/SKILL.md" in result.output


@verifies("COM-2729", note="every default answer writes a usable pool record.")
def test_init_default_login_pool_record(tmp_path, monkeypatch):
    """"""
    import io
    import json

    from click.testing import CliRunner

    from src.cli.commands import cli
    from src.extensions.symbols import plugin_symbol

    try:
        ModelPool = plugin_symbol("provider_pipeline.model_pool", "ModelPool")
        load_model_registry = plugin_symbol(
            "provider_pipeline.model_registry", "load_model_registry"
        )
    except ImportError:
        pytest.skip(NEEDS_PLUGIN)

    home = tmp_path / "user"
    config_dir = home / ".claude"
    config_dir.mkdir(parents=True)
    (config_dir / ".credentials.json").write_text("{}", encoding="utf-8")
    (config_dir / ".claude.json").write_text(
        json.dumps({"oauthAccount": {"emailAddress": "x@example.com"}}),
        encoding="utf-8",
    )
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(
        "src.agents.open_core_analysis.oss_without_plugin", lambda: False
    )

    class Terminal(io.TextIOWrapper):
        def isatty(self):
            return True

    # CliRunner replaces sys.stdin, so the terminal is faked on its wrapper class.
    monkeypatch.setattr("click.testing._NamedTextIOWrapper.isatty", Terminal.isatty)
    questions = []
    real_confirm = click.confirm

    def confirm(text, *args, **kwargs):
        questions.append((text, kwargs.get("default", False)))
        return real_confirm(text, *args, **kwargs)

    monkeypatch.setattr("click.confirm", confirm)

    def login_defaults():
        return [d for text, d in questions if "Claude login" in text]

    project = tmp_path / "proj"
    args = ["init", str(project)]
    # Empty lines take every default; the e-mail has none and is typed when asked.
    real_prompt = click.prompt

    def prompt(text, *a, **kwargs):
        if text == "Claude login (e-mail)":
            return "x@example.com"
        return real_prompt(text, *a, **kwargs)

    monkeypatch.setattr("click.prompt", prompt)

    result = CliRunner().invoke(cli, args, input="\n" * 40)

    assert result.exit_code == 0, result.output
    assert login_defaults() == [True], result.output
    entries = load_model_registry(project)
    assert [e.login for e in entries] == ["x@example.com"]
    assert entries[0].credentials.raw("config_dir") == str(config_dir.resolve())
    assert ModelPool(entries).unusable() == ()

    # A usable record turns the default to no and stays the only one.
    questions.clear()
    again = CliRunner().invoke(cli, args, input="\n" * 40)

    assert again.exit_code == 0, again.output
    assert login_defaults() == [False], again.output
    assert len(load_model_registry(project)) == 1


@verifies("COM-2057", "COM-2057.register_project")
def test_init_existing_project_registry_records_path(tmp_path, monkeypatch):
    """"""
    import json

    from click.testing import CliRunner

    from src.cli.commands import cli
    from src.config.project_registry import allocate_project_ports, register_project

    home = tmp_path / "home"
    monkeypatch.setenv("SPEC_EDITOR_HOME", str(home))
    monkeypatch.setattr("src.cli.commands_init._init_git_repo", lambda path: None)

    first = tmp_path / "se"
    first.mkdir()
    register_project(home, "se", first, home=True)
    se_ports = allocate_project_ports(home, "se")

    old_methodology = (
        "name: waterfall\nversion: '1.0'\nrelationship_types: []\naspects: []\n"
    )

    project = tmp_path / "hq-app"
    project.mkdir()
    (project / "methodology.yaml").write_text(old_methodology, encoding="utf-8")
    (project / "project.yaml").write_text("key: hq-app\n", encoding="utf-8")

    result = CliRunner().invoke(cli, ["init", "-p", str(project), "--non-interactive"])
    assert result.exit_code == 0, result.output

    reg = json.loads((home / "projects.json").read_text(encoding="utf-8"))
    assert reg["se"]["home"] is True
    rec = reg["hq-app"]
    assert rec["path"] == str(project.resolve())
    assert set(rec["ports"]) == {"mcp", "ui"}
    assert set(rec["ports"].values()).isdisjoint(se_ports.values())
    assert isinstance(rec["port_slot"], int)
    assert rec.get("home") is not True

    ports_only = tmp_path / "hq-app-ports"
    ports_only.mkdir()
    (ports_only / "methodology.yaml").write_text(old_methodology, encoding="utf-8")
    (ports_only / "project.yaml").write_text("key: hq-app-ports\n", encoding="utf-8")
    pre_ports = allocate_project_ports(home, "hq-app-ports")
    pre_slot = json.loads((home / "projects.json").read_text(encoding="utf-8"))[
        "hq-app-ports"
    ]["port_slot"]
    assert (
        "path"
        not in json.loads((home / "projects.json").read_text(encoding="utf-8"))[
            "hq-app-ports"
        ]
    )

    result2 = CliRunner().invoke(
        cli, ["init", "-p", str(ports_only), "--non-interactive"]
    )
    assert result2.exit_code == 0, result2.output

    reg2 = json.loads((home / "projects.json").read_text(encoding="utf-8"))
    assert reg2["se"]["home"] is True
    rec2 = reg2["hq-app-ports"]
    assert rec2["path"] == str(ports_only.resolve())
    assert rec2["ports"] == pre_ports
    assert rec2["port_slot"] == pre_slot
    assert rec2.get("home") is not True


@verifies("COM-2257.write_ignore_rules", "COM-2257")
def test_init_ignore_covers_tasks_dir(tmp_path, monkeypatch):
    """"""
    import inspect
    import subprocess

    from click.testing import CliRunner

    from src.cli.commands_init import _write_ignore_rules, init
    from src.config.project_runtime_paths import PROJECT_RUNTIME_PATHS

    assert "tasks/" in PROJECT_RUNTIME_PATHS
    assert '"tasks/"' not in inspect.getsource(_write_ignore_rules)

    project = tmp_path / "fresh"
    monkeypatch.setattr("src.hooks.get_plugins", lambda: [])
    result = CliRunner().invoke(
        init, ["-p", str(project), "--non-interactive", "-m", "lean"]
    )
    assert result.exit_code == 0, result.output

    lines = (project / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert lines.count("tasks/") == 1

    queued = project / "tasks" / "reengineer" / "task-1.json"
    queued.parent.mkdir(parents=True)
    queued.write_text('{"id": "task-1"}\n', encoding="utf-8")

    ignored = subprocess.run(
        ["git", "check-ignore", "-q", "tasks/reengineer/task-1.json"],
        cwd=project,
        capture_output=True,
    )
    assert ignored.returncode == 0
    status = subprocess.run(
        ["git", "status", "--porcelain", "-uall"],
        cwd=project,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert "tasks/" not in status, status


@verifies("DSC-005")
def test_init_creates_dot_spec_editor_dirs_only(tmp_path, monkeypatch):
    """Fresh init creates runtime, logs, and cache strictly under .spec-editor/ and ignores it."""
    import subprocess

    from click.testing import CliRunner

    from src.cli.commands import cli
    from src.cli.commands_init import _write_ignore_rules
    from src.config.project_runtime_paths import (
        DOT_SPEC_EDITOR_DIR,
        project_cache_dir,
        project_logs_dir,
        project_runtime_dir,
    )

    project = tmp_path / "fresh"
    monkeypatch.setattr("src.hooks.get_plugins", lambda: [])

    result = CliRunner().invoke(
        cli, ["init", "-p", str(project), "--non-interactive", "-m", "lean"]
    )
    assert result.exit_code == 0, result.output

    # Standard project directories are created; top-level runtime/ and logs/ are not.
    assert (project / "aspects").is_dir()
    assert (project / "source").is_dir()
    assert (project / "sources_raw").is_dir()
    assert (project / "tests").is_dir()
    assert not (project / "runtime").exists()
    assert not (project / "logs").exists()

    # Ephemeral runtime, logs, and cache live strictly under .spec-editor/.
    dot_dir = project / DOT_SPEC_EDITOR_DIR
    assert (dot_dir / "runtime").is_dir()
    assert (dot_dir / "logs").is_dir()
    assert (dot_dir / "cache").is_dir()
    assert project_runtime_dir(project) == dot_dir / "runtime"
    assert project_logs_dir(project) == dot_dir / "logs"
    assert project_cache_dir(project) == dot_dir / "cache"

    # .gitignore includes .spec-editor/ via _write_ignore_rules and ignores all subdirs.
    ignore_path = project / ".gitignore"
    ignore_lines = ignore_path.read_text(encoding="utf-8").splitlines()
    assert f"{DOT_SPEC_EDITOR_DIR}/" in ignore_lines
    assert ignore_lines.count(f"{DOT_SPEC_EDITOR_DIR}/") == 1

    before_bytes = ignore_path.read_bytes()
    _write_ignore_rules(project)
    assert ignore_path.read_bytes() == before_bytes

    for sub in ("runtime", "logs", "cache"):
        probe = dot_dir / sub / "probe.tmp"
        probe.write_text("ephemeral\n", encoding="utf-8")
        ignored = subprocess.run(
            ["git", "check-ignore", "-q", f"{DOT_SPEC_EDITOR_DIR}/{sub}/probe.tmp"],
            cwd=project,
            capture_output=True,
        )
        assert ignored.returncode == 0, f"{sub} probe not ignored by git"

    tracked = subprocess.run(
        ["git", "ls-files"],
        cwd=project,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.splitlines()
    assert not any(
        path.startswith((f"{DOT_SPEC_EDITOR_DIR}/", "runtime/", "logs/"))
        for path in tracked
    ), tracked
