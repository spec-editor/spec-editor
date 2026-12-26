"""spec-editor reengineer with the core package alone."""

import ast
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from unittest.mock import patch

import pytest
from click.testing import CliRunner

from src.agents.open_core_analysis import provider_configured
from src.agents.tools import _get_provider_for_project
from src.cli.commands import cli
from src.cli.commands_agents import PLUGIN_MISSING_NOTICE
from src.journal.reader import JournalReader
from src.providers.account import CONFIG_DIR_ENV
from src.providers.base import LLMProvider, LLMResponse, MessageRole, ToolCall
from src.providers.claude_code_provider import ClaudeCodeProvider
from src.providers.provider_setup import setup_account_login
from src.storage.filesystem import FilesystemStorage
from src.tracing import implements_module, verifies
from tests._methodology_fixture import SAMPLE_METHODOLOGY_PATH

implements_module("COM-2730")


REPO = Path(__file__).resolve().parents[2]
# The command with the core package alone, Ctrl-C handled as in a terminal.
CORE_ONLY_CLI = """
import signal
signal.signal(signal.SIGINT, signal.default_int_handler)
import src.hooks
src.hooks.get_plugins = lambda: []
import src.extensions.registry as extensions
extensions._registered, extensions._discovery_attempted = {}, True
import src.cli.commands_agents as agents
agents.agent_runtime_present = lambda: False
from src.cli.commands import cli
from src.cli.commands_agents import PLUGIN_MISSING_NOTICE
from src.journal.reader import JournalReader
cli()
"""


@verifies("COM-2730.fail_on_pool_rejection", "COM-2730")
def test_reengineer_no_model_account(tmp_path, monkeypatch):
    """

    No account: one line, exit 1, nothing written. With only the record init
    writes, the account check passes and the core's provider runs on it (E2).
    """
    monkeypatch.delenv("SPEC_EDITOR__AGENT_1__PROVIDER", raising=False)
    # The core package alone: no plugin, no filled extension point.
    monkeypatch.setattr("src.hooks.get_plugins", lambda: [])
    monkeypatch.setattr("src.extensions.registry._registered", {})
    monkeypatch.setattr("src.extensions.registry._discovery_attempted", True)
    monkeypatch.setattr("src.cli.commands_agents.agent_runtime_present", lambda: False)
    project = tmp_path / "project"
    project.mkdir()
    (project / "methodology.yaml").write_text("name: t\n", encoding="utf-8")

    def files():
        return {p: p.read_bytes() for p in project.rglob("*") if p.is_file()}

    def reengineer():
        with (
            patch("src.mcp.system_tools.handle_system_command") as system,
            patch("src.config.settings.create_provider") as build,
        ):
            out = CliRunner().invoke(
                cli,
                ["reengineer", str(project), "-p", str(project)],
                env={"SPEC_EDITOR_QUIET": "1"},
            )
        system.assert_not_called()
        build.assert_not_called()
        return out

    for profile in ("", "oss"):
        from src import tracing as _tracing

        with _tracing._dropped_lock:
            _tracing._dropped_tally.clear()
        monkeypatch.setenv("SPEC_EDITOR_PROFILE", profile)
        before = files()
        out = reengineer()
        assert out.exit_code == 1, out.output
        assert isinstance(out.exception, SystemExit), out.exception
        assert out.output.splitlines() == [
            "No model account is set up; set one up with: "
            "spec-editor account setup ALIAS --provider claude-code"
        ]
        assert files() == before

    # A logged-in configuration directory, as init's default ~/.claude is:
    # the pool rejects a missing one (missing_config_dir) by design.
    config_dir = tmp_path / "claude"
    config_dir.mkdir()
    # what the CLI itself writes on login; holds no credentials here
    (config_dir / ".claude.json").write_text(
        '{"oauthAccount": {"emailAddress": "dev@example.com"}}', encoding="utf-8"
    )
    setup_account_login(project, "dev@example.com", config_dir)

    assert provider_configured(str(project))
    assert "No model account" not in reengineer().output
    provider = _get_provider_for_project(str(project))
    assert isinstance(provider, ClaudeCodeProvider)
    assert provider._model == "opus"
    assert provider._account.account_id == "dev@example.com"
    assert provider._account.env == {CONFIG_DIR_ENV: str(config_dir.resolve())}


@verifies("COM-2822.keep_model_across_runs", "COM-2822")
def test_reengineer_repeat_and_interrupt(tmp_path):
    """

    The command as a real process with a stand-in ``claude`` binary: Ctrl-C in
    the second batch ends the run and the model call, keeps the first batch's
    element readable; later runs add elements and delete none.
    """
    shutil.copy(SAMPLE_METHODOLOGY_PATH, tmp_path / "methodology.yaml")
    (tmp_path / "claude-config").mkdir()
    # what the CLI itself writes on login; holds no credentials here
    (tmp_path / "claude-config" / ".claude.json").write_text(
        '{"oauthAccount": {"emailAddress": "dev@example.com"}}', encoding="utf-8"
    )
    setup_account_login(tmp_path, "dev@example.com", tmp_path / "claude-config")
    code = tmp_path / "code"
    code.mkdir()
    for number in range(4):  # two prompt batches
        (code / f"m{number}.py").write_text("x = 1\n" * 4000, encoding="utf-8")
    title, hang, pid_file = (tmp_path / n for n in ("title", "hang", "pid"))
    binary = tmp_path / "bin" / "claude"
    binary.parent.mkdir()
    binary.write_text(
        f"""#!{sys.executable}
import json, os, pathlib, sys, time
prompt = sys.stdin.read()
second = "batch 2/2" in prompt
if second and pathlib.Path({str(hang)!r}).exists():
    pathlib.Path({str(pid_file)!r}).write_text(str(os.getpid()))
    time.sleep(600)
name = pathlib.Path({str(title)!r}).read_text() + (" two" if second else " one")
sources = [line[4:].strip() for line in prompt.splitlines() if line.startswith("--- ")]
element = dict(
    aspect="modules",
    element_type="module",
    title=name,
    content=name,
    provenance_sources=sources,
)
answer = json.dumps(dict(elements=[element]))
event = dict(type="result", subtype="success", is_error=False, result=answer)
print(json.dumps(event))
""",
        encoding="utf-8",
    )
    binary.chmod(0o755)
    command = [sys.executable, "-c", CORE_ONLY_CLI, "reengineer", str(code)]
    command += ["-p", str(tmp_path)]
    env = {**os.environ, "PATH": f"{binary.parent}{os.pathsep}{os.environ['PATH']}"}

    def start():
        return subprocess.Popen(
            command,
            cwd=REPO,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            start_new_session=True,
        )

    def run():
        # The stand-in model links nothing: coverage is met, the connectivity
        # pass makes no progress and the run ends partial (COM-2656).
        proc = start()
        out, _ = proc.communicate(timeout=120)
        assert proc.returncode == 2, out
        assert "end: connectivity: no progress" in out, out

    def model():
        storage = FilesystemStorage(tmp_path)
        return {
            storage.read_element(s.id).title: s.id
            for s in storage.list_all()
            if s.aspect != "sources"
        }

    title.write_text("First")
    hang.touch()
    proc = start()
    try:
        deadline = time.monotonic() + 90
        while not (pid_file.exists() and pid_file.read_text()):
            assert proc.poll() is None, proc.communicate()[0]
            assert time.monotonic() < deadline, "the second model call never started"
            time.sleep(0.05)
        os.killpg(proc.pid, signal.SIGINT)  # Ctrl-C of the terminal
        out, _ = proc.communicate(timeout=30)
    finally:
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait(timeout=10)
    assert proc.returncode == 1, out
    assert "interrupted: 1 elements" in out, out
    assert "Traceback" not in out, out
    # the command and the model call each lead their own process group
    for group in (proc.pid, int(pid_file.read_text())):
        with pytest.raises(ProcessLookupError):
            os.killpg(group, 0)
    interrupted = model()
    assert set(interrupted) == {"First one"}

    hang.unlink()
    run()
    first = model()
    assert set(first) == {"First one", "First two"}
    assert interrupted.items() <= first.items()

    title.write_text("Second")
    run()
    second = model()
    assert set(second) == {"First one", "First two", "Second one", "Second two"}
    assert first.items() <= second.items()


@verifies("COM-384.classify_module_ownership", "COM-384", "COM-1704")
def test_reengineer_public_core_end_to_end(tmp_path):
    """The real command with every plugin package unimportable and a scripted
    ``claude`` binary: an element reaches the model with no plugin refusal, the
    public-tree audit passes, and the run reports passes, coverage counters and
    an end reason (E4).

    """
    shutil.copy(SAMPLE_METHODOLOGY_PATH, tmp_path / "methodology.yaml")
    (tmp_path / "claude-config").mkdir()
    # what the CLI itself writes on login; holds no credentials here
    (tmp_path / "claude-config" / ".claude.json").write_text(
        '{"oauthAccount": {"emailAddress": "dev@example.com"}}', encoding="utf-8"
    )
    setup_account_login(tmp_path, "dev@example.com", tmp_path / "claude-config")
    code = tmp_path
    # one route the scripted model never models: a second pass of its phase
    # runs and moves nothing
    (code / "shop.py").write_text(
        '@app.get("/buy")\ndef buy():\n    return 1\n', encoding="utf-8"
    )
    element = {"aspect": "modules", "element_type": "module", "title": "Shop"}
    answer = json.dumps({"elements": [{**element, "content": "Sells."}]})
    event = {"type": "result", "subtype": "success", "is_error": False}
    reply = json.dumps({**event, "result": answer})
    binary = tmp_path / "bin" / "claude"
    binary.parent.mkdir()
    binary.write_text(
        f"#!{sys.executable}\nimport sys\nsys.stdin.read()\nprint({reply!r})\n",
        encoding="utf-8",
    )
    binary.chmod(0o755)
    # No plugin is discovered and any import of a package under plugins/ fails,
    # so all of the run is public core.
    hidden = [p.parent.name for p in REPO.glob("plugins/*/src/*/__init__.py")]
    # The tree under test goes first on the import path, and the run itself
    # proves the core loaded from it, not from an installed copy.
    script = (
        f"import sys\nsys.path.insert(0, {str(REPO)!r})\n"
        f"sys.modules.update(dict.fromkeys({hidden!r}))\n"
        "import pathlib, src\n"
        "loaded = pathlib.Path(src.__file__).resolve()\n"
        f"assert loaded == pathlib.Path({str(REPO / 'src' / '__init__.py')!r}), loaded\n"
        "import src.hooks\nsrc.hooks._discover = lambda: []\n" + CORE_ONLY_CLI
    )

    run = subprocess.run(
        [sys.executable, "-c", script, "reengineer", "--json"],
        cwd=tmp_path,
        env={**os.environ, "PATH": f"{binary.parent}{os.pathsep}{os.environ['PATH']}"},
        capture_output=True,
        text=True,
        timeout=120,
    )

    output = run.stdout + run.stderr
    assert run.returncode == 2, output
    storage = FilesystemStorage(tmp_path)
    assert [
        storage.read_element(s.id).title
        for s in storage.list_all()
        if s.aspect != "sources"
    ] == ["Shop"]
    events = [e.model_dump_json() for e in JournalReader(tmp_path).iter_events()]
    assert events, "the run left no journal to check"
    for refusal in (PLUGIN_MISSING_NOTICE, "commercial plugin", *hidden):
        assert refusal not in output
        assert not [e for e in events if refusal in e]

    audit = subprocess.run(
        [sys.executable, str(REPO / "scripts" / "check_public_tree.py")],
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert audit.returncode == 0, audit.stdout + audit.stderr
    assert "nothing flagged" in audit.stdout

    # The report holds the real values: completed phases, passes, found and
    # modelled per counter of the public definition, and the end reason.
    from src.agents.reengineer_coverage import PHASE_COUNTERS, coverage

    result = json.loads(run.stdout.splitlines()[-1])
    assert result["status"] == "partial", result
    assert [line for line in run.stderr.splitlines() if line.startswith("phase: ")] == [
        "phase: structure started (0 elements written)",
        "phase: structure ended (1 elements written)",
        "phase: devops started (1 elements written)",
        "phase: devops ended (1 elements written)",
        "phase: api started (1 elements written)",
        "phase: api ended (1 elements written)",
        "phase: ui started (1 elements written)",
        "phase: ui ended (1 elements written)",
        "phase: behaviour started (1 elements written)",
        "phase: behaviour ended (1 elements written)",
        "phase: api started (1 elements written)",
        "phase: api ended (1 elements written)",
    ], output
    assert result["phases_completed"] == [
        "structure",
        "devops",
        "ui",
        "behaviour",
    ], result
    assert result["passes"] == 2, result
    assert result["end_reason"] == "no progress: routes did not move", result
    elements = [storage.read_element(s.id) for s in storage.list_all()]
    expected = coverage(code, elements)
    assert result["coverage"] == expected, result
    counters = {c for owned in PHASE_COUNTERS.values() for c in owned}
    assert set(result["coverage"]["found"]) == counters
    assert set(result["coverage"]["modelled"]) == counters
    # every counter carries a found and a modelled figure, never null or empty
    for figures in (result["coverage"]["found"], result["coverage"]["modelled"]):
        assert all(type(n) is int and n >= 0 for n in figures.values()), result
    assert result["coverage"]["found"]["routes"] == 1
    assert result["coverage"]["modelled"]["routes"] == 0
    assert "pass 2: api" in run.stderr, output


@verifies("COM-384.classify_module_ownership", "COM-384")
@pytest.mark.parametrize(
    ("models_route", "max_passes", "passes", "ended", "calls"),
    [
        (True, 10, 2, "coverage met", 6),
        (False, 10, 2, "no progress: routes did not move", 6),
        (False, 1, 1, "pass budget of 1 spent", 5),
    ],
)
def test_core_run_takes_further_passes(
    tmp_path, models_route, max_passes, passes, ended, calls
):
    """

    The core-only run takes another pass of the phases owning a short coverage
    counter, naming the uncredited items, until the public end_reason stops it.
    """
    import asyncio

    from src.agents.open_core_analysis import run_open_core_reengineer
    from src.agents.reengineer_coverage import coverage
    from src.agents.tools import system_caller
    from src.config.methodology import load_methodology

    shutil.copy(
        SAMPLE_METHODOLOGY_PATH,
        tmp_path / "methodology.yaml",
    )
    code = tmp_path / "code"
    code.mkdir()
    (code / "api.py").write_text(
        '@app.get("/buy")\ndef buy():\n    return 1\n', encoding="utf-8"
    )
    prompts: list[tuple[str, str]] = []

    async def analyst(name, context):
        text = context["source_text"]
        phase = text.split("Model this code. Phase ")[1].split(":")[0]
        prompts.append((phase, text))
        title, aspect, etype = ("Shop", "modules", "module")
        extra = {}
        if phase == "api" and models_route and len(prompts) > 5:
            title, aspect, etype = ("/buy", "implementation", "api_endpoint")
            extra = {"provenance_source": "api.py:1"}
        element = {"aspect": aspect, "element_type": etype, "title": title, **extra}
        return {"elements": [{**element, "content": title}]}

    storage = FilesystemStorage(tmp_path)
    with system_caller(tmp_path):
        result = asyncio.run(
            run_open_core_reengineer(
                storage,
                load_methodology(tmp_path / "methodology.yaml"),
                code,
                analyst,
                str(tmp_path),
                max_passes=max_passes,
            )
        )

    assert result["status"] == ("ok" if models_route else "partial"), result
    assert result["passes"] == passes
    assert result["end_reason"] == ended
    phases = ["structure", "devops", "api", "ui", "behaviour"]
    assert [p for p, _ in prompts] == (phases + ["api"])[:calls]
    assert result["phases_completed"] == [
        p for p in phases if p != "api" or models_route
    ]
    if calls > 5:
        further = prompts[5][1]
        assert "Coverage is still short" in further and "routes: api.py" in further
    assert not any("Coverage is still short" in t for _, t in prompts[:5])
    elements = [storage.read_element(s.id) for s in storage.list_all()]
    assert result["coverage"] == coverage(code, elements)
    assert result["coverage"]["found"]["routes"] == 1
    assert result["coverage"]["modelled"]["routes"] == (1 if models_route else 0)


@verifies("COM-384.classify_module_ownership", "COM-384")
def test_reengineer_single_definition():
    """Coverage, end reason, both counter tables and the pass ceiling are each
    defined once among the module-level definitions of the public Python
    sources, in reengineer_coverage (E4).

    """
    names = ("coverage", "end_reason", "_MODELLED_TYPES", "PHASE_COUNTERS")
    names += ("MAX_PASSES",)
    found: dict[str, list[str]] = {name: [] for name in names}
    for root in ("src", "data", "scripts"):
        for path in sorted((REPO / root).rglob("*.py")):
            nodes: list[ast.AST] = list(ast.parse(path.read_bytes()).body)
            while nodes:
                node = nodes.pop()
                if isinstance(
                    node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
                ):
                    defined = [node.name]  # its body is not module level
                else:
                    targets = getattr(node, "targets", [getattr(node, "target", None)])
                    defined = [
                        n.id
                        for t in targets
                        if isinstance(node, (ast.Assign, ast.AnnAssign)) and t
                        for n in ast.walk(t)
                        if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)
                    ]
                    # if, try, with, loop and match blocks stay module level
                    nodes += ast.iter_child_nodes(node)
                for name in set(defined) & found.keys():
                    found[name].append(path.relative_to(REPO).as_posix())

    assert found == {name: ["src/agents/reengineer_coverage.py"] for name in names}


class ScriptedToolProvider(LLMProvider):
    """Plays one list of tool calls per phase, one call per turn."""

    def __init__(self, script):
        self.script = script
        self.phases = []
        self.results = []
        self.tools = set()

    def supports_tools(self):
        return True

    async def complete(self, messages, tools=None, temperature=0.7, max_tokens=4096):
        self.tools |= {t.name for t in tools or []}
        user_prompt = next(m.content for m in messages if m.role == MessageRole.USER)
        phase = user_prompt.split("Model this code. Phase ")[1].split(":")[0]
        turns = [json.loads(m.content) for m in messages if m.role == MessageRole.TOOL]
        if turns:
            self.results.append(turns[-1])
        else:
            self.phases.append(phase)
        calls = self.script[phase]
        if len(turns) == len(calls):
            return LLMResponse(content="Done.")
        name, arguments = calls[len(turns)]
        if callable(arguments):
            arguments = arguments(turns)
        call = ToolCall(id=f"c{len(turns)}", name=name, arguments=arguments)
        return LLMResponse(tool_calls=[call])


@verifies("COM-2815.run_reengineer_in_process")
def test_in_process_runner(tmp_path, monkeypatch):
    """

    The command with a scripted provider: the five phases, then a connectivity
    pass that adds nothing (COM-2656), run in order on the open-core analysis
    runner (provider_analyst, spied), its tools read the files of the code
    folder only and write the model; no system command, queue
    or background process is used, no plugin notice is printed, and the summary
    gives elements per aspect and coverage.
    """
    monkeypatch.setattr("src.hooks.get_plugins", lambda: [])
    monkeypatch.setattr("src.cli.commands_agents.agent_runtime_present", lambda: False)
    monkeypatch.setattr(
        "src.cli.commands_agents.require_usable_model_pool", lambda *a, **k: None
    )
    shutil.copy(
        SAMPLE_METHODOLOGY_PATH,
        tmp_path / "methodology.yaml",
    )
    code = tmp_path / "code"
    code.mkdir()
    (code / "shop.py").write_text("def buy():\n    return 1\n", encoding="utf-8")
    (code / "Makefile").write_text("build:\n\ttrue\n", encoding="utf-8")
    (code / ".env").write_text("TOKEN=secret\n", encoding="utf-8")
    (tmp_path / "outside.py").write_text("def outside(): pass\n", encoding="utf-8")
    (code / "link.py").symlink_to(tmp_path / "outside.py")

    def write(aspect, element_type, title, parent=None, provenance_source=None):
        def arguments(results):
            found = {"aspect": aspect, "element_type": element_type, "title": title}
            if parent is not None:
                found["parent"] = results[parent]["element_id"]
            if provenance_source is not None:
                found["provenance_source"] = provenance_source
            return found

        return ("write_element", arguments)

    def link(results):
        return {
            "source_id": results[1]["element_id"],
            "rel_type": "interacts_with",
            "target_id": results[0]["element_id"],
        }

    provider = ScriptedToolProvider(
        {
            "structure": [
                ("get_file_tree", {}),
                ("read_file", {"path": "shop.py"}),
                ("read_file", {"path": ".env"}),
                ("read_file", {"path": "../outside.py"}),
                ("read_file", {"path": "link.py"}),
                ("search_code", {"pattern": "def |TOKEN"}),
                write("modules", "module", "Shop", provenance_source="shop.py:1"),
                ("search_elements", {"query": "Shop"}),
            ],
            "devops": [write("implementation", "build_artifact", "Package")],
            "api": [write("implementation", "api_endpoint", "/buy")],
            "ui": [
                write("user_interface", "section", "Store"),
                write("user_interface", "screen", "Cart", parent=0),
                ("add_relationship", link),
            ],
            "behaviour": [
                write("user_scenarios", "high_level_scenario", "Shopping"),
                write("user_scenarios", "detailed_scenario", "Buy", parent=0),
                (
                    "add_relationship",
                    lambda r: {
                        "source_id": r[0]["element_id"],
                        "rel_type": "interacts_with",
                        "target_id": "SCR-001",
                    },
                ),
                (
                    "add_relationship",
                    lambda r: {
                        "source_id": r[1]["element_id"],
                        "rel_type": "interacts_with",
                        "target_id": "SCR-001",
                    },
                ),
            ],
            "connectivity": [],
        }
    )
    monkeypatch.setattr(
        "src.agents.tools._get_provider_for_project", lambda path: provider
    )
    # The runner of the open-core analysis, spied: every phase call must go
    # through the runner it builds for the project's provider.
    import src.agents.open_core_analysis as open_core

    real_analyst = open_core.provider_analyst
    runners, runner_calls = [], []

    def spy_analyst(given):
        runners.append(given)
        runner = real_analyst(given)

        async def run(name, context):
            runner_calls.append(name)
            return await runner(name, context)

        return run

    monkeypatch.setattr(open_core, "provider_analyst", spy_analyst)
    # Any child process must have ended when the command returns, and no
    # thread or process it started may outlive it.
    real_popen = subprocess.Popen
    children = []

    def popen(*args, **kwargs):
        child = real_popen(*args, **kwargs)
        children.append(child)
        return child

    threads_before = set(threading.enumerate())
    with (
        patch("src.mcp.system_tools.handle_system_command") as system,
        patch("subprocess.Popen", side_effect=popen),
        patch("multiprocessing.Process.start") as process_start,
        patch("src.cli.commands_agents._require_plugin") as require_plugin,
    ):
        out = CliRunner().invoke(
            cli,
            ["reengineer", str(code), "-p", str(tmp_path)],
            env={"SPEC_EDITOR_QUIET": "1"},
        )

    assert out.exit_code == 2, out.output
    system.assert_not_called()
    process_start.assert_not_called()
    require_plugin.assert_not_called()
    assert [c for c in children if c.poll() is None] == []
    assert [t for t in threading.enumerate() if t not in threads_before] == []
    assert runners == [provider] * 6
    assert runner_calls == ["reengineer"] * 6
    assert PLUGIN_MISSING_NOTICE not in out.output
    assert "commercial plugin" not in out.output
    assert "plugin" not in out.output.lower(), out.output
    phases = ["structure", "devops", "api", "ui", "behaviour", "connectivity"]
    assert provider.phases == phases
    printed = [x for x in out.output.splitlines() if x.startswith("phase: ")]
    assert printed == [
        "phase: structure started (0 elements written)",
        "phase: structure ended (1 elements written)",
        "phase: devops started (1 elements written)",
        "phase: devops ended (2 elements written)",
        "phase: api started (2 elements written)",
        "phase: api ended (3 elements written)",
        "phase: ui started (3 elements written)",
        "phase: ui ended (5 elements written)",
        "phase: behaviour started (5 elements written)",
        "phase: behaviour ended (7 elements written)",
        "phase: connectivity started (7 elements written)",
        "phase: connectivity ended (7 elements written)",
    ]
    assert {"get_file_tree", "read_file", "search_code", "write_element"} <= (
        provider.tools
    )
    results = provider.results
    assert results[0]["files"] == ["Makefile", "shop.py"]
    assert "def buy" in results[1]["content"]
    assert [r["status"] for r in results[2:5]] == ["error"] * 3
    assert results[5]["matches"] == ["shop.py:1: def buy():"]
    linked = [r for r in results if r.get("status") == "error"]
    assert len(linked) == 3, linked
    storage = FilesystemStorage(tmp_path)
    found = [
        storage.read_element(s.id) for s in storage.list_all() if s.aspect != "sources"
    ]
    elements = {e.title: e for e in found}
    assert set(elements) == {
        "Shop",
        "Package",
        "/buy",
        "Store",
        "Cart",
        "Shopping",
        "Buy",
    }, out.output
    assert elements["Cart"].parent == elements["Store"].id
    assert elements["Buy"].parent == elements["Shopping"].id
    assert (
        "elements written per aspect: modules 1, implementation 2, "
        "user_interface 2, user_scenarios 2"
    ) in out.output
    # coverage of the plugin summary (COM-2654), from the public counters
    from src.agents.reengineer_coverage import coverage, format_coverage_line

    expected = coverage(code, found, None)
    assert "routes" in expected["found"] and "screens" in expected["found"]
    assert f"coverage (modelled/found): {format_coverage_line(expected)}" in out.output
    assert "passes: 2; end: connectivity: no progress" in out.output


@verifies("COM-2897.cap_coverage_counts", "COM-2897")
def test_reengineer_coverage_capped_at_found(tmp_path):
    """Coverage counters cap modelled at found so modelled never exceeds found."""
    from src.agents.reengineer_coverage import (
        cap_coverage_counts,
        coverage,
        found_items,
        modelled_counts,
    )

    # Direct cap_coverage_counts check: over-counted keys cap at found, others stay.
    capped = cap_coverage_counts(
        {"backend_feature_folders": 2, "screens": 1, "routes": 3, "entities": 0},
        {"backend_feature_folders": 5, "screens": 4, "routes": 2, "entities": 3},
    )
    assert capped == {
        "backend_feature_folders": 2,
        "screens": 1,
        "routes": 2,
        "entities": 0,
    }

    # End-to-end coverage() check on a tree with 2 feature folders, 1 screen, 1 route.
    code = tmp_path / "code"
    (code / "src" / "billing").mkdir(parents=True)
    (code / "src" / "auth").mkdir(parents=True)
    (code / "screens").mkdir(parents=True)
    (code / "src" / "billing" / "api.py").write_text(
        '@app.get("/pay")\ndef pay():\n    return 1\n', encoding="utf-8"
    )
    (code / "src" / "auth" / "service.py").write_text(
        "def check():\n    return True\n", encoding="utf-8"
    )
    (code / "screens" / "Home.tsx").write_text(
        "export default function Home() { return null; }\n", encoding="utf-8"
    )

    elements = (
        [
            {"id": f"MOD-{i}", "element_type": "module", "title": f"Module {i}"}
            for i in range(1, 6)
        ]
        + [
            {"id": f"SCR-{i}", "element_type": "screen", "title": f"Screen {i}"}
            for i in range(1, 4)
        ]
        + [
            {"id": "API-1", "element_type": "api_endpoint", "title": "/pay"},
            {"id": "API-2", "element_type": "api_endpoint", "title": "/refund"},
            {"id": "ENT-1", "element_type": "entity", "title": "Invoice"},
        ]
    )

    raw = modelled_counts(elements, None, found_items(code))
    assert raw["backend_feature_folders"] == 5
    assert raw["screens"] == 3
    assert raw["routes"] == 2
    assert raw["entities"] == 1

    cov = coverage(code, elements)
    assert cov["found"]["backend_feature_folders"] == 2
    assert cov["modelled"]["backend_feature_folders"] == 2
    assert cov["found"]["screens"] == 1
    assert cov["modelled"]["screens"] == 1
    assert cov["found"]["routes"] == 1
    assert cov["modelled"]["routes"] == 1
    assert cov["found"]["entities"] == 0
    assert cov["modelled"]["entities"] == 0
    for key, found in cov["found"].items():
        assert cov["modelled"][key] <= found, (key, cov)


@verifies("COM-2747.validate_reengineer_pass", "COM-2747")
def test_reengineer_derived_from_and_parent_folder(tmp_path):
    """A reengineer pass writes elements carrying derived_from of the run's
    source under their parent's folder, giving no traceability_no_derived_from
    and no report_misplaced_element_files warning (A3, E3).
    """
    import asyncio

    from src.agents.open_core_analysis import run_open_core_reengineer
    from src.agents.reengineer_coverage import validate_reengineer_pass
    from src.agents.tools import system_caller
    from src.config.methodology import load_methodology
    from src.mcp.validator import validate

    shutil.copy(
        SAMPLE_METHODOLOGY_PATH,
        tmp_path / "methodology.yaml",
    )
    methodology = load_methodology(tmp_path / "methodology.yaml")
    code = tmp_path / "code"
    (code / "screens").mkdir(parents=True)
    (code / "api.py").write_text(
        '@app.get("/buy")\ndef buy():\n    return 1\n', encoding="utf-8"
    )
    (code / "screens" / "Cart.tsx").write_text(
        "export default function Cart() { return null; }\n", encoding="utf-8"
    )

    ids: dict[str, str] = {}

    async def analyst(name, context):
        phase = context["source_text"].split("Model this code. Phase ")[1].split(":")[0]
        call_tool = context["call_tool"]
        if phase == "structure":
            return {
                "elements": [
                    {
                        "aspect": "modules",
                        "element_type": "module",
                        "title": "Shop",
                        "content": "Shop module",
                    }
                ]
            }
        if phase == "devops":
            res = await call_tool(
                "write_element",
                {
                    "aspect": "implementation",
                    "element_type": "code_artifact",
                    "title": "Backend",
                    "content": "Backend service",
                    "provenance_source": "api.py:1",
                },
            )
            assert res["status"] == "ok", res
            ids["Backend"] = res["element_id"]
            return {}
        if phase == "api":
            res = await call_tool(
                "write_element",
                {
                    "aspect": "implementation",
                    "element_type": "api_endpoint",
                    "title": "/buy",
                    "content": "GET /buy",
                    "parent": ids["Backend"],
                    "provenance_source": "api.py:1",
                },
            )
            assert res["status"] == "ok", res
            return {}
        if phase == "ui":
            sec = await call_tool(
                "write_element",
                {
                    "aspect": "user_interface",
                    "element_type": "section",
                    "title": "Store",
                    "content": "Store section",
                    "provenance_source": "screens/Cart.tsx:1",
                },
            )
            assert sec["status"] == "ok", sec
            ids["Store"] = sec["element_id"]
            return {
                "elements": [
                    {
                        "aspect": "user_interface",
                        "element_type": "screen",
                        "title": "Cart",
                        "content": "Cart screen",
                        "parent": sec["element_id"],
                    },
                ]
            }
        if phase == "behaviour":
            sec = await call_tool(
                "write_element",
                {
                    "aspect": "user_scenarios",
                    "element_type": "high_level_scenario",
                    "title": "Shopping",
                    "content": "Shopping flow",
                },
            )
            assert sec["status"] == "ok", sec
            det = await call_tool(
                "write_element",
                {
                    "aspect": "user_scenarios",
                    "element_type": "detailed_scenario",
                    "title": "Buy",
                    "content": "Buy item",
                    "parent": sec["element_id"],
                },
            )
            assert det["status"] == "ok", det
            for sid in (sec["element_id"], det["element_id"]):
                rel = await call_tool(
                    "add_relationship",
                    {
                        "source_id": sid,
                        "rel_type": "interacts_with",
                        "target_id": ids["Store"],
                    },
                )
                assert rel["status"] == "ok", rel
            return {}
        return {}

    storage = FilesystemStorage(tmp_path)
    with system_caller(tmp_path):
        result = asyncio.run(
            run_open_core_reengineer(
                storage,
                methodology,
                code,
                analyst,
                str(tmp_path),
            )
        )

    assert result["status"] == "ok", result
    sources = storage.list_aspect("sources")
    assert len(sources) == 1, sources
    run_source_id = sources[0].id

    written_ids = set(result["written"])
    assert len(written_ids) == 7, result
    parented = 0
    for eid in written_ids:
        el = storage.read_element(eid)
        assert run_source_id in el.derived_from, (eid, el.derived_from)
        if el.parent:
            parented += 1
            rel = Path(storage.get_element_path(eid))
            assert rel.parent.name == el.parent, (eid, rel, el.parent)
            assert len(rel.parts) >= 3, (eid, rel)
    assert parented == 3

    assert validate_reengineer_pass(storage, methodology, written_ids) == []

    report = validate(storage, methodology, fix=False)
    findings = [
        f for f in (*report.errors, *report.warnings) if f.element_id in written_ids
    ]
    assert not [f for f in findings if "traceability_no_derived_from" in f.message], (
        findings
    )
    assert not [f for f in findings if "report_misplaced_element_files" in f.message], (
        findings
    )


@verifies("COM-2902.find_elements_for_file", "COM-2902")
def test_reengineer_element_names_all_source_files(tmp_path):
    """Provenance records every source file an element is built from, persists
    it through frontmatter roundtrips, unions source files on merge, and
    resolves a changed file against every recorded provenance path."""
    from src.agents.reengineer_coverage import find_elements_for_file, modelled_counts
    from src.storage.models import Element, ElementStatus, Provenance, merge_provenance
    from src.storage.parser import element_to_frontmatter, frontmatter_to_element

    # Provenance normalizes primary source and deduplicates all source paths.
    prov = Provenance(
        source="src/billing/api.py:12",
        sources=[
            "src/billing/service.py:5",
            "src/billing/api.py:12",
            "src/billing/repo.py",
        ],
        confidence=0.8,
    )
    assert prov.source == "src/billing/api.py:12"
    assert prov.sources == [
        "src/billing/api.py:12",
        "src/billing/service.py:5",
        "src/billing/repo.py",
    ]

    # When only sources are supplied, the first becomes the primary source.
    from_list = Provenance(sources=["src/a.py:1", "src/b.py"])
    assert from_list.source == "src/a.py:1"
    assert from_list.sources == ["src/a.py:1", "src/b.py"]

    # Frontmatter serialization and deserialization roundtrip every source file.
    el = Element(
        id="MOD-001",
        aspect="modules",
        element_type="module",
        title="Billing",
        status=ElementStatus.REVIEWED,
        provenance=prov,
        content="Billing module",
    )
    fm = element_to_frontmatter(el)
    assert fm["provenance"]["source"] == "src/billing/api.py:12"
    assert fm["provenance"]["sources"] == [
        "src/billing/api.py:12",
        "src/billing/service.py:5",
        "src/billing/repo.py",
    ]
    parsed = frontmatter_to_element(fm, el.content)
    assert parsed.provenance is not None
    assert parsed.provenance.source == "src/billing/api.py:12"
    assert parsed.provenance.sources == [
        "src/billing/api.py:12",
        "src/billing/service.py:5",
        "src/billing/repo.py",
    ]

    # YAML null sources reads cleanly with the primary source retained.
    fm_null = {**fm, "provenance": {"source": "src/only.py:1", "sources": None}}
    parsed_null = frontmatter_to_element(fm_null, "")
    assert parsed_null.provenance is not None
    assert parsed_null.provenance.source == "src/only.py:1"
    assert parsed_null.provenance.sources == ["src/only.py:1"]

    # Direct merge_provenance unions source paths and keeps primary + max confidence.
    merged_prov = merge_provenance(
        prov,
        Provenance(
            source="src/billing/models.py:3",
            sources=["src/billing/repo.py", "src/billing/models.py:3"],
            confidence=0.95,
        ),
    )
    assert merged_prov is not None
    assert merged_prov.source == "src/billing/api.py:12"
    assert merged_prov.sources == [
        "src/billing/api.py:12",
        "src/billing/service.py:5",
        "src/billing/repo.py",
        "src/billing/models.py:3",
    ]
    assert merged_prov.confidence == 0.95

    # FilesystemStorage persists all sources and unions them on title-dedup merge and update.
    store = FilesystemStorage(tmp_path)
    first = store.write_element(el)
    assert not first.merged

    # Title-dedup merge into MOD-001 unions the new source files.
    second = store.write_element(
        Element(
            id="MOD-002",
            aspect="modules",
            element_type="module",
            title="Billing",
            status=ElementStatus.REVIEWED,
            provenance=Provenance(
                source="src/billing/models.py:3",
                sources=["src/billing/models.py:3", "src/billing/worker.py"],
                confidence=0.95,
            ),
            content="Billing module with models and worker",
        ),
        dedupe_by_title=True,
    )
    assert second.merged
    assert second.element_id == "MOD-001"
    after_dedup = store.read_element("MOD-001")
    assert after_dedup.provenance is not None
    assert after_dedup.provenance.source == "src/billing/api.py:12"
    assert after_dedup.provenance.sources == [
        "src/billing/api.py:12",
        "src/billing/service.py:5",
        "src/billing/repo.py",
        "src/billing/models.py:3",
        "src/billing/worker.py",
    ]
    assert after_dedup.provenance.confidence == 0.95

    # Update by ID preserves existing provenance when omitted and unions when new sources arrive.
    store.write_element(
        Element(
            id="MOD-001",
            aspect="modules",
            element_type="module",
            title="Billing",
            status=ElementStatus.REVIEWED,
            content="Updated content without provenance",
        ),
        intent="update",
    )
    after_omit = store.read_element("MOD-001")
    assert after_omit.provenance is not None
    assert after_omit.provenance.sources == after_dedup.provenance.sources

    store.write_element(
        Element(
            id="MOD-001",
            aspect="modules",
            element_type="module",
            title="Billing",
            status=ElementStatus.REVIEWED,
            provenance=Provenance(
                source="src/billing/events.py:7",
                sources=["src/billing/events.py:7", "src/billing/api.py:12"],
                confidence=0.9,
            ),
            content="Updated content with extra provenance",
        ),
        intent="update",
    )
    after_update = store.read_element("MOD-001")
    assert after_update.provenance is not None
    assert after_update.provenance.source == "src/billing/api.py:12"
    assert after_update.provenance.sources == [
        "src/billing/api.py:12",
        "src/billing/service.py:5",
        "src/billing/repo.py",
        "src/billing/models.py:3",
        "src/billing/worker.py",
        "src/billing/events.py:7",
    ]
    assert after_update.provenance.confidence == 0.95

    # find_elements_for_file resolves a change to any recorded file (e.g. the third file),
    # with or without line numbers, leading ./, backslashes, or an absolute path.
    other = Element(
        id="MOD-009",
        aspect="modules",
        element_type="module",
        title="Auth",
        status=ElementStatus.REVIEWED,
        provenance=Provenance(source="src/auth/login.py:1"),
        content="Auth module",
    )
    elements = [el, other]
    assert [e.id for e in find_elements_for_file("src/billing/repo.py", elements)] == [
        "MOD-001"
    ]
    assert [
        e.id for e in find_elements_for_file("src/billing/service.py:99", elements)
    ] == ["MOD-001"]
    assert [e.id for e in find_elements_for_file("./src/billing/api.py", elements)] == [
        "MOD-001"
    ]
    assert [e.id for e in find_elements_for_file(r"src\billing\repo.py", elements)] == [
        "MOD-001"
    ]
    assert [
        e.id
        for e in find_elements_for_file(
            tmp_path / "src" / "billing" / "repo.py", elements, code_dir=tmp_path
        )
    ] == ["MOD-001"]
    # Relative filename at repo root does not falsely match nested src/billing/repo.py.
    assert find_elements_for_file("repo.py", elements) == []
    assert find_elements_for_file("src/other/repo.py", elements) == []

    # Persisted unioned sources are all discoverable via find_elements_for_file.
    assert [
        e.id for e in find_elements_for_file("src/billing/worker.py", [after_update])
    ] == ["MOD-001"]
    assert [
        e.id for e in find_elements_for_file("src/billing/events.py", [after_update])
    ] == ["MOD-001"]

    # Multi-file provenance credits every listed file in modelled_counts.
    multi_screen = Element(
        id="MOD-010",
        aspect="modules",
        element_type="module",
        title="Checkout",
        status=ElementStatus.REVIEWED,
        provenance=Provenance(
            source="src/checkout/api.py:1",
            sources=["src/checkout/api.py:1", "screens/Checkout.tsx:10"],
        ),
        content="Checkout module",
    )
    counts = modelled_counts(
        [multi_screen],
        items={
            "routes": ["src/checkout/api.py"],
            "screens": ["screens/Checkout.tsx"],
        },
    )
    assert counts["routes"] == 1
    assert counts["screens"] == 1


@verifies(
    "COM-2903.unnamed_source_files",
    "COM-2903.build_unnamed_files_pass_task",
    "COM-2903",
)
def test_reengineer_unnamed_source_files_repeated_run(tmp_path):
    """unnamed_source_files reports the share of unnamed non-test source files
    ordered largest first; build_unnamed_files_pass_task and
    run_open_core_reengineer execute repeated-run passes on the largest unnamed
    files without deleting existing elements, stopping on 0 unnamed, no
    progress, or budget end."""
    import asyncio

    from src.agents.open_core_analysis import run_open_core_reengineer
    from src.agents.reengineer_coverage import (
        build_unnamed_files_pass_task,
        find_elements_for_file,
        unnamed_source_files,
    )
    from src.agents.tools import system_caller
    from src.config.methodology import load_methodology
    from src.storage.models import Element, ElementStatus, Provenance

    code = tmp_path / "code"
    (code / "src" / "billing" / "reports").mkdir(parents=True)
    (code / "src" / "billing" / "alerts").mkdir(parents=True)
    (code / "src" / "billing" / "utils").mkdir(parents=True)
    (code / "src" / "billing" / "__tests__").mkdir(parents=True)
    (code / "tests").mkdir(parents=True)
    (code / "node_modules" / "pkg").mkdir(parents=True)

    # Named multi-file module (3 source files).
    (code / "src" / "billing" / "api.py").write_text("x = 1\n" * 40, encoding="utf-8")
    (code / "src" / "billing" / "service.py").write_text(
        "x = 2\n" * 50, encoding="utf-8"
    )
    (code / "src" / "billing" / "repo.py").write_text("x = 3\n" * 30, encoding="utf-8")

    # Unnamed non-test source files of distinct sizes (largest first: exporter, notifier, format).
    (code / "src" / "billing" / "reports" / "exporter.py").write_text(
        "r = 1\n" * 400, encoding="utf-8"
    )
    (code / "src" / "billing" / "alerts" / "notifier.ts").write_text(
        "export const n = 1;\n" * 45, encoding="utf-8"
    )
    (code / "src" / "billing" / "utils" / "format.py").write_text(
        "f = 1\n" * 20, encoding="utf-8"
    )

    # Test files and skipped directories must be excluded from total/unnamed counts.
    (code / "tests" / "test_billing.py").write_text("t = 1\n" * 900, encoding="utf-8")
    (code / "src" / "billing" / "alerts" / "notifier.test.ts").write_text(
        "test('n', () => {});\n" * 300, encoding="utf-8"
    )
    (code / "src" / "billing" / "__tests__" / "Billing.tsx").write_text(
        "export const T = 1;\n" * 200, encoding="utf-8"
    )
    (code / "node_modules" / "pkg" / "index.js").write_text(
        "module.exports = 1;\n" * 500, encoding="utf-8"
    )
    (code / "README.md").write_text("# Docs\n" * 500, encoding="utf-8")

    def seed_project(name: str):
        project = tmp_path / name
        project.mkdir()
        (project / "project.yaml").write_text(
            f"key: {name}\nid: {name}\n", encoding="utf-8"
        )
        shutil.copy(
            SAMPLE_METHODOLOGY_PATH,
            project / "methodology.yaml",
        )
        methodology = load_methodology(project / "methodology.yaml")
        store = FilesystemStorage(project)
        store.write_element(
            Element(
                id="SRC-001",
                aspect="sources",
                element_type="source",
                title="Reengineer: code",
                status=ElementStatus.CONFIRMED,
                content="Source codebase",
            )
        )
        store.write_element(
            Element(
                id="MOD-001",
                aspect="modules",
                element_type="module",
                title="Billing",
                status=ElementStatus.REVIEWED,
                provenance=Provenance(
                    source="src/billing/api.py:1",
                    sources=[
                        "src/billing/api.py:1",
                        "src/billing/service.py:1",
                        "src/billing/repo.py:1",
                    ],
                ),
                content="Billing module",
            )
        )
        return project, methodology, store

    def phase_of(context: dict) -> str:
        return context["source_text"].split("Model this code. Phase ")[1].split(":")[0]

    # 1. Measure unnamed source files and verify limit/task formatting.
    project, methodology, store = seed_project("progress")
    before_elements = [store.read_element(s.id) for s in store.list_all()]
    before_ids = {e.id for e in before_elements}
    report = unnamed_source_files(code, before_elements)
    assert report["total"] == 6
    assert report["named"] == 3
    assert report["unnamed"] == 3
    assert report["share"] == pytest.approx(0.5)
    assert [entry["path"] for entry in report["largest"]] == [
        "src/billing/reports/exporter.py",
        "src/billing/alerts/notifier.ts",
        "src/billing/utils/format.py",
    ]
    sizes = [entry["size"] for entry in report["largest"]]
    assert sizes == sorted(sizes, reverse=True)
    for excluded in (
        "tests/test_billing.py",
        "src/billing/alerts/notifier.test.ts",
        "src/billing/__tests__/Billing.tsx",
        "node_modules/pkg/index.js",
        "README.md",
    ):
        assert excluded not in report["unnamed_files"]

    limited = unnamed_source_files(code, before_elements, limit=2)
    assert [entry["path"] for entry in limited["largest"]] == [
        "src/billing/reports/exporter.py",
        "src/billing/alerts/notifier.ts",
    ]
    limited_task = build_unnamed_files_pass_task(report, limit=2)
    assert "3 of 6" in limited_task and "50.0%" in limited_task
    assert "+1 more" in limited_task and "Delete nothing" in limited_task

    # 2. Repeated run via run_open_core_reengineer progresses across unnamed-files
    # passes ordered largest first, merges into existing elements without deleting
    # them, and stops with "coverage met" once 0 unnamed source files remain.
    progress_prompts: list[tuple[str, str]] = []

    async def progress_analyst(name, context):
        phase = phase_of(context)
        text = context["source_text"]
        progress_prompts.append((phase, text))
        if phase == "structure":
            return {"elements": []}
        if len(progress_prompts) == 2:
            # First unnamed_files pass models the largest unnamed file.
            return {
                "elements": [
                    {
                        "aspect": "modules",
                        "element_type": "module",
                        "title": "Reporting",
                        "content": "Exports billing reports",
                        "provenance_source": "src/billing/reports/exporter.py:1",
                    }
                ]
            }
        # Second unnamed_files pass merges format.py into existing Billing and adds Alerts.
        res = await context["call_tool"](
            "write_element",
            {
                "aspect": "modules",
                "element_type": "module",
                "title": "Billing",
                "content": "Billing module with formatting helper",
                "provenance_source": "src/billing/utils/format.py:1",
                "change_reason": "Add formatting helper source file to Billing module",
            },
        )
        assert res["status"] == "ok" and res.get("merged"), res
        return {
            "elements": [
                {
                    "aspect": "modules",
                    "element_type": "module",
                    "title": "Alerts",
                    "content": "Dispatches billing alerts",
                    "provenance_source": "src/billing/alerts/notifier.ts:1",
                }
            ]
        }

    with system_caller(project):
        result = asyncio.run(
            run_open_core_reengineer(
                store,
                methodology,
                code,
                progress_analyst,
                str(project),
                phases=("structure",),
                max_passes=5,
            )
        )

    assert result["status"] == "ok", result
    assert result["passes"] == 3, result
    assert result["end_reason"] == "coverage met", result
    assert [p for p, _ in progress_prompts] == [
        "structure",
        "unnamed_files",
        "unnamed_files",
    ]
    pass2_header = progress_prompts[1][1].split("--- ")[0]
    assert "3 of 6" in pass2_header and "50.0%" in pass2_header
    assert pass2_header.index("src/billing/reports/exporter.py") < pass2_header.index(
        "src/billing/alerts/notifier.ts"
    )
    assert pass2_header.index("src/billing/alerts/notifier.ts") < pass2_header.index(
        "src/billing/utils/format.py"
    )
    assert "Delete nothing" in pass2_header
    for excluded in (
        "tests/test_billing.py",
        "src/billing/alerts/notifier.test.ts",
        "src/billing/__tests__/Billing.tsx",
        "node_modules/pkg/index.js",
        "README.md",
    ):
        assert excluded not in pass2_header

    pass3_header = progress_prompts[2][1].split("--- ")[0]
    assert "2 of 6" in pass3_header and "33.3%" in pass3_header
    assert pass3_header.index("src/billing/alerts/notifier.ts") < pass3_header.index(
        "src/billing/utils/format.py"
    )
    assert "src/billing/reports/exporter.py" not in pass3_header

    after_elements = [store.read_element(s.id) for s in store.list_all()]
    after_ids = {e.id for e in after_elements}
    assert before_ids <= after_ids
    assert result["unnamed_source_files"]["unnamed"] == 0
    assert result["unnamed_source_files"]["share"] == 0.0
    assert build_unnamed_files_pass_task(result["unnamed_source_files"]) == ""

    billing = store.read_element("MOD-001")
    assert billing.provenance is not None
    assert set(billing.provenance.sources) == {
        "src/billing/api.py:1",
        "src/billing/service.py:1",
        "src/billing/repo.py:1",
        "src/billing/utils/format.py:1",
    }
    assert [
        e.title
        for e in find_elements_for_file(
            "src/billing/reports/exporter.py", after_elements
        )
    ] == ["Reporting"]
    assert [
        e.title
        for e in find_elements_for_file(
            "src/billing/alerts/notifier.ts", after_elements
        )
    ] == ["Alerts"]
    assert [
        e.id
        for e in find_elements_for_file("src/billing/utils/format.py", after_elements)
    ] == ["MOD-001"]
    assert [
        e.id for e in find_elements_for_file("src/billing/repo.py", after_elements)
    ] == ["MOD-001"]

    # 3. Repeated run stops on no progress and keeps existing elements intact.
    stalled_project, stalled_methodology, stalled_store = seed_project("stalled")
    stalled_prompts: list[tuple[str, str]] = []

    async def stalled_analyst(name, context):
        phase = phase_of(context)
        stalled_prompts.append((phase, context["source_text"]))
        if phase == "structure":
            return {
                "elements": [
                    {
                        "aspect": "modules",
                        "element_type": "module",
                        "title": "Billing",
                        "content": "Billing module",
                    }
                ]
            }
        return {"elements": []}

    with system_caller(stalled_project):
        stalled = asyncio.run(
            run_open_core_reengineer(
                stalled_store,
                stalled_methodology,
                code,
                stalled_analyst,
                str(stalled_project),
                phases=("structure",),
                max_passes=5,
            )
        )

    assert stalled["passes"] == 2, stalled
    assert stalled["end_reason"].startswith("unnamed source files: no progress"), (
        stalled
    )
    assert stalled["unnamed_source_files"]["unnamed"] == 3
    assert [p for p, _ in stalled_prompts] == ["structure", "unnamed_files"]
    assert "src/billing/reports/exporter.py" in stalled_prompts[1][1]
    assert before_ids <= {s.id for s in stalled_store.list_all()}

    # 4. Repeated run stops when pass budget is spent even after making progress,
    # keeping all existing and newly created elements.
    budget_project, budget_methodology, budget_store = seed_project("budget")
    budget_prompts: list[tuple[str, str]] = []

    async def budget_analyst(name, context):
        phase = phase_of(context)
        budget_prompts.append((phase, context["source_text"]))
        if phase == "structure":
            return {"elements": []}
        return {
            "elements": [
                {
                    "aspect": "modules",
                    "element_type": "module",
                    "title": "Reporting",
                    "content": "Exports billing reports",
                    "provenance_source": "src/billing/reports/exporter.py:1",
                }
            ]
        }

    with system_caller(budget_project):
        budgeted = asyncio.run(
            run_open_core_reengineer(
                budget_store,
                budget_methodology,
                code,
                budget_analyst,
                str(budget_project),
                phases=("structure",),
                max_passes=2,
            )
        )

    assert budgeted["passes"] == 2, budgeted
    assert budgeted["end_reason"].startswith(
        "unnamed source files: pass budget of 2 spent"
    ), budgeted
    assert budgeted["unnamed_source_files"]["unnamed"] == 2
    assert [p for p, _ in budget_prompts] == ["structure", "unnamed_files"]
    budget_elements = [budget_store.read_element(s.id) for s in budget_store.list_all()]
    assert before_ids <= {e.id for e in budget_elements}
    assert [
        e.title
        for e in find_elements_for_file(
            "src/billing/reports/exporter.py", budget_elements
        )
    ] == ["Reporting"]


@verifies("REQ-490")
def test_in_process_reengineer_records_kpis_findings_and_blocks_tool_own_writes(
    tmp_path, monkeypatch
):
    """Init + in-process reengineer records role KPIs and repeated tool failures
    in the installation store while blocking tool-own writes to project aspects."""
    from src.config.project_registry import registry_home
    from src.roles.self_improvement import (
        _tool_store_dir,
        computed_role_kpis,
        role_kpi_values,
    )

    monkeypatch.setattr("src.hooks.get_plugins", lambda: [])
    monkeypatch.setattr("src.cli.commands_agents.agent_runtime_present", lambda: False)
    monkeypatch.setattr(
        "src.cli.commands_agents.require_usable_model_pool", lambda *a, **k: None
    )

    project = tmp_path / "sample"
    project.mkdir()
    runner = CliRunner()
    init_out = runner.invoke(cli, ["init", "-p", str(project), "--non-interactive"])
    assert init_out.exit_code == 0, init_out.output

    code = project / "code"
    code.mkdir()
    (code / "shop.py").write_text("def buy():\n    return 1\n", encoding="utf-8")

    provider = ScriptedToolProvider(
        {
            "structure": [
                ("search_code", {"pattern": "[unclosed-1"}),
                ("search_code", {"pattern": "[unclosed-2"}),
                ("search_code", {"pattern": "[unclosed-3"}),
                (
                    "write_element",
                    {
                        "aspect": "metrics",
                        "element_type": "kpi",
                        "title": "Reengineer cost per run",
                    },
                ),
                (
                    "write_element",
                    {
                        "aspect": "roles",
                        "element_type": "role",
                        "title": "reengineer",
                    },
                ),
                (
                    "write_element",
                    {
                        "aspect": "runs",
                        "element_type": "run",
                        "title": "reengineer run 1",
                    },
                ),
                (
                    "write_element",
                    {
                        "aspect": "sources",
                        "element_type": "source",
                        "title": "tool search_code fails repeatedly",
                    },
                ),
                (
                    "write_element",
                    {
                        "aspect": "modules",
                        "element_type": "module",
                        "title": "Shop",
                        "content": "Handles purchases.",
                        "provenance_source": "shop.py:1",
                    },
                ),
            ],
            "connectivity": [],
        }
    )
    monkeypatch.setattr(
        "src.agents.tools._get_provider_for_project", lambda path: provider
    )

    out = runner.invoke(
        cli,
        ["reengineer", str(code), "-p", str(project), "--phases", "structure"],
        env={"SPEC_EDITOR_QUIET": "1"},
    )
    assert out.exit_code in (0, 2), out.output

    # The 3 bad regex searches and the 4 tool-own write attempts all failed;
    # the user-code module write succeeded.
    assert [r.get("status") for r in provider.results[:3]] == ["error"] * 3
    assert [r.get("status") for r in provider.results[3:7]] == ["error"] * 4
    assert provider.results[7]["status"] == "ok"

    # Project aspects hold no role, kpi, run, or tool-finding elements.
    storage = FilesystemStorage(project)
    all_elements = [storage.read_element(s.id) for s in storage.list_all()]
    assert not any(e.element_type in {"role", "kpi", "run"} for e in all_elements)
    assert not any(
        "search_code" in (e.title + "\n" + (e.content or "")) for e in all_elements
    )
    assert not list((project / "aspects").rglob("*reengineer*"))
    assert not list((project / "aspects").rglob("KPI-*.md"))
    assert any(e.aspect == "modules" and e.title == "Shop" for e in all_elements)

    # Reengineer KPIs are readable from the installation store outside the project.
    store = _tool_store_dir(project)
    assert store.is_relative_to(registry_home())
    assert not store.is_relative_to(project)
    kpis = role_kpi_values(project, "reengineer")
    assert {entry["key"] for entry in kpis.values()} == {
        "positive_outcome_share",
        "cost_per_run",
    }
    assert all(entry["value"] is not None for entry in kpis.values())
    assert set(kpis) <= set(computed_role_kpis(project))

    # Repeated search_code failure was recorded in the installation store.
    findings_file = store / "findings.jsonl"
    assert findings_file.is_file()
    rows = [json.loads(line) for line in findings_file.read_text().splitlines()]
    search_findings = [r for r in rows if r["tool"] == "search_code"]
    assert len(search_findings) == 1
    assert search_findings[0]["role"] == "reengineer"
    assert "3 times in a row" in search_findings[0]["detail"]


@verifies("REQ-490")
def test_in_process_reengineer_blocks_tool_own_json_doc_elements(tmp_path):
    """JSON-document answers in run_open_core_reengineer never write tool-own
    elements into project aspects and still record reengineer KPIs."""
    import asyncio

    from src.agents.open_core_analysis import run_open_core_reengineer
    from src.agents.tools import system_caller
    from src.config.methodology import load_methodology
    from src.roles.self_improvement import role_kpi_values

    shutil.copy(
        SAMPLE_METHODOLOGY_PATH,
        tmp_path / "methodology.yaml",
    )
    methodology = load_methodology(tmp_path / "methodology.yaml")
    code = tmp_path / "code"
    code.mkdir()
    (code / "catalogue.py").write_text("ITEMS = []\n", encoding="utf-8")

    prompts: list[str] = []

    async def analyst(name, context):
        prompts.append(context["source_text"])
        return {
            "elements": [
                {
                    "aspect": "metrics",
                    "element_type": "kpi",
                    "title": "Reengineer cost per run",
                    "content": "Tool KPI",
                },
                {
                    "aspect": "sources",
                    "element_type": "source",
                    "title": "tool search_code fails repeatedly",
                    "content": "Tool finding",
                },
                {
                    "aspect": "roles",
                    "element_type": "role",
                    "title": "reengineer",
                    "content": "Tool role",
                },
                {
                    "aspect": "modules",
                    "element_type": "module",
                    "title": "Catalogue",
                    "content": "Stores catalogue items.",
                    "provenance_source": "catalogue.py:1",
                },
            ]
        }

    with system_caller(tmp_path):
        result = asyncio.run(
            run_open_core_reengineer(
                FilesystemStorage(tmp_path),
                methodology,
                code,
                analyst,
                str(tmp_path),
                ("structure",),
            )
        )

    assert prompts
    assert "metrics/kpi" not in prompts[0]
    assert result["status"] == "partial"
    assert "tool-own element" in result["message"]
    assert "writes no sources" in result["message"]

    storage = FilesystemStorage(tmp_path)
    all_elements = [storage.read_element(s.id) for s in storage.list_all()]
    assert not any(e.element_type in {"role", "kpi", "run"} for e in all_elements)
    assert [e.title for e in all_elements if e.aspect != "sources"] == ["Catalogue"]
    assert not any("search_code" in e.title for e in all_elements)

    kpis = role_kpi_values(tmp_path, "reengineer")
    assert {entry["key"] for entry in kpis.values()} == {
        "positive_outcome_share",
        "cost_per_run",
    }


@verifies("COM-2967", "COM-2967.anchor_reengineer_element")
def test_reengineer_writes_symbol_anchor(tmp_path, monkeypatch):
    """anchor_reengineer_element, open-core reengineer (tool and JSON-doc write
    paths), and the reengineer MCP guard write each element with a stable symbol
    anchor (module path plus function, route, or class) rather than only a line
    number, persist it through frontmatter/storage, and survive line shifts."""
    import asyncio

    from src.agents.open_core_analysis import (
        anchor_reengineer_element,
        provider_analyst,
        run_open_core_reengineer,
    )
    from src.agents.tools import system_caller
    from src.config.methodology import load_methodology
    from src.mcp.server_handler import MCPHandler
    from src.storage.code_locations import resolve_code_location_anchor
    from src.storage.models import Element, ElementStatus, Provenance
    from src.storage.parser import element_to_frontmatter, frontmatter_to_element

    code = tmp_path / "code"
    (code / "src" / "billing").mkdir(parents=True)
    api_py = code / "src" / "billing" / "api.py"
    api_py.write_text(
        '@app.post("/invoices")\ndef create_invoice(amount: int) -> int:\n    return amount\n',
        encoding="utf-8",
    )
    service_py = code / "src" / "billing" / "service.py"
    service_py.write_text(
        "class InvoiceService:\n    def bill(self, amount: int) -> int:\n        return amount\n",
        encoding="utf-8",
    )
    cart_ts = code / "src" / "billing" / "cart.ts"
    cart_ts.write_text(
        "export function checkout(): boolean {\n  return true;\n}\n",
        encoding="utf-8",
    )

    # 1. Direct anchor_reengineer_element on a multi-file fixture.
    route_anchor = anchor_reengineer_element(
        code_dir=code,
        provenance_source="src/billing/api.py:1",
        title="/invoices",
        element_type="api_endpoint",
    )
    assert route_anchor["provenance_symbol"] == "src/billing/api.py::POST /invoices"
    assert route_anchor["provenance_symbols"] == [
        "src/billing/api.py::POST /invoices",
        "src/billing/api.py::create_invoice",
    ]

    method_anchor = anchor_reengineer_element(
        code_dir=code,
        provenance_source="src/billing/service.py:2",
        title="Billing Service",
        element_type="module",
    )
    assert (
        method_anchor["provenance_symbol"]
        == "src/billing/service.py::InvoiceService.bill"
    )

    class_anchor = anchor_reengineer_element(
        code_dir=code,
        provenance_source="src/billing/service.py:1",
        title="InvoiceService",
        element_type="module",
    )
    assert class_anchor["provenance_symbol"] == "src/billing/service.py::InvoiceService"

    ts_anchor = anchor_reengineer_element(
        code_dir=code,
        provenance_source="src/billing/cart.ts:1",
        title="Cart",
        element_type="module",
    )
    assert ts_anchor["provenance_symbol"] == "src/billing/cart.ts::checkout"

    sym_only = anchor_reengineer_element(
        code_dir=code,
        provenance_symbol="src/billing/api.py::create_invoice",
    )
    assert sym_only["provenance_symbol"] == "src/billing/api.py::create_invoice"
    assert sym_only["provenance_source"] == "src/billing/api.py:2"

    explicit_plus_extra = anchor_reengineer_element(
        code_dir=code,
        provenance_source="src/billing/api.py:1",
        provenance_sources=["src/billing/api.py:1", "src/billing/service.py:2"],
        provenance_symbol="src/billing/api.py::POST /invoices",
    )
    assert (
        explicit_plus_extra["provenance_symbol"] == "src/billing/api.py::POST /invoices"
    )
    assert explicit_plus_extra["provenance_symbols"] == [
        "src/billing/api.py::POST /invoices",
        "src/billing/service.py::InvoiceService.bill",
    ]

    # 2. End-to-end run_open_core_reengineer via tool-calling write_element path.
    tool_proj = tmp_path / "tool_proj"
    tool_proj.mkdir()
    shutil.copy(
        SAMPLE_METHODOLOGY_PATH,
        tool_proj / "methodology.yaml",
    )
    methodology = load_methodology(tool_proj / "methodology.yaml")
    provider = ScriptedToolProvider(
        {
            "structure": [
                (
                    "write_element",
                    {
                        "aspect": "modules",
                        "element_type": "module",
                        "title": "Billing Service",
                        "content": "Bills invoices.",
                        "provenance_source": "src/billing/service.py:2",
                    },
                ),
                (
                    "write_element",
                    {
                        "aspect": "modules",
                        "element_type": "module",
                        "title": "Billing Service",
                        "content": "Bills invoices.",
                        "provenance_source": "src/billing/api.py:2",
                    },
                ),
                (
                    "write_element",
                    {
                        "aspect": "modules",
                        "element_type": "module",
                        "title": "Cart",
                        "content": "Cart checkout.",
                        "provenance_source": "src/billing/cart.ts:1",
                        "provenance_symbol": "src/billing/cart.ts::checkout",
                    },
                ),
            ],
            "api": [
                (
                    "write_element",
                    {
                        "aspect": "implementation",
                        "element_type": "api_endpoint",
                        "title": "/invoices",
                        "content": "Creates an invoice.",
                        "provenance_source": "src/billing/api.py:1",
                    },
                ),
            ],
        }
    )
    tool_storage = FilesystemStorage(tool_proj)
    with system_caller(tool_proj):
        asyncio.run(
            run_open_core_reengineer(
                tool_storage,
                methodology,
                code,
                provider_analyst(provider),
                str(tool_proj),
                phases=("structure", "api"),
                max_passes=1,
            )
        )

    # Re-read from fresh FilesystemStorage to verify frontmatter persistence on disk.
    reloaded = FilesystemStorage(tool_proj)
    by_title = {
        reloaded.read_element(s.id).title: reloaded.read_element(s.id)
        for s in reloaded.list_all()
        if s.aspect != "sources"
    }
    assert set(by_title) == {"Billing Service", "Cart", "/invoices"}

    billing_el = by_title["Billing Service"]
    assert billing_el.provenance is not None
    assert billing_el.provenance.source == "src/billing/service.py:2"
    assert billing_el.provenance.symbol == "src/billing/service.py::InvoiceService.bill"
    assert billing_el.provenance.symbols == [
        "src/billing/service.py::InvoiceService.bill",
        "src/billing/api.py::create_invoice",
    ]

    cart_el = by_title["Cart"]
    assert cart_el.provenance is not None
    assert cart_el.provenance.symbol == "src/billing/cart.ts::checkout"

    route_el = by_title["/invoices"]
    assert route_el.provenance is not None
    assert route_el.provenance.source == "src/billing/api.py:1"
    assert route_el.provenance.symbol == "src/billing/api.py::POST /invoices"
    assert route_el.provenance.symbols == [
        "src/billing/api.py::POST /invoices",
        "src/billing/api.py::create_invoice",
    ]

    # 3. End-to-end run_open_core_reengineer via JSON-doc apply_analysis_doc path.
    doc_proj = tmp_path / "doc_proj"
    doc_proj.mkdir()
    shutil.copy(
        SAMPLE_METHODOLOGY_PATH,
        doc_proj / "methodology.yaml",
    )

    async def doc_analyst(_name, _context):
        return {
            "elements": [
                {
                    "aspect": "modules",
                    "element_type": "module",
                    "title": "Billing API",
                    "content": "Creates invoices.",
                    "provenance_source": "src/billing/api.py:2",
                },
                {
                    "aspect": "modules",
                    "element_type": "module",
                    "title": "Invoice Class",
                    "content": "Invoice service class.",
                    "provenance_source": "src/billing/service.py:1",
                },
            ]
        }

    doc_storage = FilesystemStorage(doc_proj)
    with system_caller(doc_proj):
        asyncio.run(
            run_open_core_reengineer(
                doc_storage,
                methodology,
                code,
                doc_analyst,
                str(doc_proj),
                phases=("structure",),
                max_passes=1,
            )
        )
    doc_reloaded = FilesystemStorage(doc_proj)
    doc_by_title = {
        doc_reloaded.read_element(s.id).title: doc_reloaded.read_element(s.id)
        for s in doc_reloaded.list_all()
        if s.aspect != "sources"
    }
    assert doc_by_title["Billing API"].provenance is not None
    assert (
        doc_by_title["Billing API"].provenance.symbol
        == "src/billing/api.py::create_invoice"
    )
    assert doc_by_title["Invoice Class"].provenance is not None
    assert (
        doc_by_title["Invoice Class"].provenance.symbol
        == "src/billing/service.py::InvoiceService"
    )

    # Every reengineered element's anchor resolves live and survives line shifts.
    for el in (*by_title.values(), *doc_by_title.values()):
        resolved = resolve_code_location_anchor(el, code, include_markers=False)
        assert resolved["is_stale"] is False, (el.title, resolved)
        assert resolved["resolved"], (el.title, resolved)

    api_py.write_text(
        "# shift 1\n# shift 2\n# shift 3\n# shift 4\n# shift 5\n"
        + api_py.read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    shifted_route = resolve_code_location_anchor(route_el, code, include_markers=False)
    assert shifted_route["is_stale"] is False
    assert shifted_route["resolved"][0]["symbol"] == "POST /invoices"
    assert shifted_route["resolved"][0]["line"] == 7

    # 4. Reengineer MCP guard accepts and preserves symbol anchors alongside file paths.
    mcp_proj = tmp_path / "mcp_proj"
    mcp_proj.mkdir()
    shutil.copy(
        SAMPLE_METHODOLOGY_PATH,
        mcp_proj / "methodology.yaml",
    )
    monkeypatch.setenv("SPEC_EDITOR_MCP_ROLE", "reengineer")
    monkeypatch.setenv("SPEC_EDITOR_MCP_CODE_DIR", str(code))
    handler = MCPHandler(project_path=mcp_proj)

    def _mcp_write_raw(args: dict) -> dict:
        return handler._dispatch_tool({"name": "write_element", "arguments": args})

    def _mcp_write(args: dict) -> dict:
        resp = _mcp_write_raw(args)
        assert not resp.get("isError"), resp
        return json.loads(resp["content"][0]["text"])

    refused = _mcp_write_raw(
        {
            "aspect": "modules",
            "element_type": "module",
            "title": "No Provenance",
            "content": "Missing code reference.",
            "intent": "create",
        }
    )
    assert refused.get("isError") is True
    assert "provenance" in refused["content"][0]["text"].lower()

    by_line = _mcp_write(
        {
            "aspect": "modules",
            "element_type": "module",
            "title": "MCP Billing",
            "content": "MCP written with line ref only.",
            "provenance_source": "src/billing/service.py:2",
            "intent": "create",
        }
    )
    assert by_line["status"] == "ok", by_line

    by_symbol_only = _mcp_write(
        {
            "aspect": "modules",
            "element_type": "module",
            "title": "MCP Symbol Only",
            "content": "MCP written with symbol anchor only.",
            "provenance_symbol": "src/billing/api.py::create_invoice",
            "intent": "create",
        }
    )
    assert by_symbol_only["status"] == "ok", by_symbol_only

    mcp_storage = FilesystemStorage(mcp_proj)
    mcp_line_el = mcp_storage.read_element(by_line["element_id"])
    assert mcp_line_el.provenance is not None
    assert (
        mcp_line_el.provenance.symbol == "src/billing/service.py::InvoiceService.bill"
    )
    mcp_sym_el = mcp_storage.read_element(by_symbol_only["element_id"])
    assert mcp_sym_el.provenance is not None
    assert mcp_sym_el.provenance.symbol == "src/billing/api.py::create_invoice"
    assert mcp_sym_el.provenance.source == "src/billing/api.py:7"

    # 5. Frontmatter omits symbol keys when absent and parses YAML null cleanly.
    plain = Element(
        id="MOD-901",
        aspect="modules",
        element_type="module",
        title="Plain",
        status=ElementStatus.REVIEWED,
        provenance=Provenance(source="src/plain.py:1"),
        content="Plain module.",
    )
    plain_fm = element_to_frontmatter(plain)
    assert "symbol" not in plain_fm["provenance"]
    assert "symbols" not in plain_fm["provenance"]
    parsed_null = frontmatter_to_element(
        {
            **plain_fm,
            "provenance": {
                "source": "src/only.py:1",
                "sources": None,
                "symbol": None,
                "symbols": None,
            },
        },
        "",
    )
    assert parsed_null.provenance is not None
    assert parsed_null.provenance.symbol == ""
    assert parsed_null.provenance.symbols == []


@verifies("COM-2967", "COM-2967.apply_marker_consent")
def test_reengineer_markers_require_consent(tmp_path, monkeypatch):
    """apply_marker_consent and spec-editor reengineer leave customer source
    files untouched unless explicit consent is supplied via CLI flag or an
    affirmative answer, and add idempotent @implements comment markers only
    when consent is explicitly given."""
    import asyncio

    from src.agents.open_core_analysis import (
        apply_marker_consent,
        run_open_core_reengineer,
    )
    from src.agents.tools import system_caller
    from src.code_index.markers import resolve_marker_symbol, scan_comment_markers
    from src.config.methodology import load_methodology
    from src.storage.models import Element, ElementStatus, Provenance

    # 1. Direct apply_marker_consent gating on a fixture with Python + TS files.
    project = tmp_path / "proj"
    project.mkdir()
    shutil.copy(
        SAMPLE_METHODOLOGY_PATH,
        project / "methodology.yaml",
    )
    code = tmp_path / "code"
    code.mkdir()
    py_file = code / "shop.py"
    py_original = '@app.get("/buy")\ndef buy():\n    return 1\n'
    py_file.write_text(py_original, encoding="utf-8")
    ts_file = code / "cart.ts"
    ts_original = "export function checkout() {\n  return true;\n}\n"
    ts_file.write_text(ts_original, encoding="utf-8")

    storage = FilesystemStorage(project)
    storage.write_element(
        Element(
            id="MOD-001",
            aspect="modules",
            element_type="module",
            title="Shop",
            status=ElementStatus.REVIEWED,
            provenance=Provenance(
                source="shop.py:2",
                symbol="shop.py::buy",
            ),
            content="Handles purchases.",
        )
    )
    storage.write_element(
        Element(
            id="MOD-002",
            aspect="modules",
            element_type="module",
            title="Cart",
            status=ElementStatus.REVIEWED,
            provenance=Provenance(
                source="cart.ts:1",
                symbol="cart.ts::checkout",
            ),
            content="Handles cart checkout.",
        )
    )

    # Without consent (default, False, negative answer, or explicit refusal),
    # customer source files remain completely untouched.
    for kwargs in (
        {},
        {"consent": False},
        {"answer": "no"},
        {"consent": False, "answer": "yes"},
    ):
        outcome = apply_marker_consent(storage, code, ["MOD-001", "MOD-002"], **kwargs)
        assert outcome["consented"] is False
        assert outcome["marked"] == []
        assert outcome["files_modified"] == []
        assert py_file.read_text(encoding="utf-8") == py_original
        assert ts_file.read_text(encoding="utf-8") == ts_original

    # Explicit affirmative answer adds valid, symbol-anchored @implements markers.
    outcome = apply_marker_consent(storage, code, ["MOD-001", "MOD-002"], answer="yes")
    assert outcome["consented"] is True
    assert set(outcome["files_modified"]) == {"cart.ts", "shop.py"}
    py_marked = py_file.read_text(encoding="utf-8")
    ts_marked = ts_file.read_text(encoding="utf-8")
    ast.parse(py_marked)
    py_markers = scan_comment_markers(py_marked)
    ts_markers = scan_comment_markers(ts_marked)
    assert [
        (m.element_id, resolve_marker_symbol(py_marked, m.line)) for m in py_markers
    ] == [("MOD-001", "buy")]
    assert [
        (m.element_id, resolve_marker_symbol(ts_marked, m.line)) for m in ts_markers
    ] == [("MOD-002", "checkout")]

    # Re-applying with consent=True is idempotent and does not duplicate markers.
    repeat = apply_marker_consent(storage, code, ["MOD-001", "MOD-002"], consent=True)
    assert repeat["consented"] is True
    assert repeat["marked"] == []
    assert repeat["files_modified"] == []
    assert {s["reason"] for s in repeat["skipped"]} == {"already_marked"}
    assert py_file.read_text(encoding="utf-8") == py_marked
    assert ts_file.read_text(encoding="utf-8") == ts_marked

    # 2. run_open_core_reengineer leaves files untouched unless add_markers=True.
    run_proj = tmp_path / "run_proj"
    run_proj.mkdir()
    shutil.copy(
        SAMPLE_METHODOLOGY_PATH,
        run_proj / "methodology.yaml",
    )
    run_code = tmp_path / "run_code"
    run_code.mkdir()
    billing_py = run_code / "billing.py"
    billing_original = "def create_invoice():\n    return 42\n"
    billing_py.write_text(billing_original, encoding="utf-8")

    async def analyst(_name, _context):
        return {
            "elements": [
                {
                    "aspect": "modules",
                    "element_type": "module",
                    "title": "Billing",
                    "content": "Creates invoices.",
                    "provenance_source": "billing.py:1",
                }
            ]
        }

    run_storage = FilesystemStorage(run_proj)
    methodology = load_methodology(run_proj / "methodology.yaml")
    with system_caller(run_proj):
        no_consent = asyncio.run(
            run_open_core_reengineer(
                run_storage,
                methodology,
                run_code,
                analyst,
                str(run_proj),
                phases=("structure",),
                max_passes=1,
            )
        )
    assert no_consent["markers"]["consented"] is False
    assert billing_py.read_text(encoding="utf-8") == billing_original

    with system_caller(run_proj):
        with_consent = asyncio.run(
            run_open_core_reengineer(
                run_storage,
                methodology,
                run_code,
                analyst,
                str(run_proj),
                phases=("structure",),
                max_passes=1,
                add_markers=True,
            )
        )
    assert with_consent["markers"]["consented"] is True
    assert with_consent["markers"]["files_modified"] == ["billing.py"]
    billing_marked = billing_py.read_text(encoding="utf-8")
    ast.parse(billing_marked)
    billing_markers = scan_comment_markers(billing_marked)
    assert len(billing_markers) == 1
    assert (
        resolve_marker_symbol(billing_marked, billing_markers[0].line)
        == "create_invoice"
    )

    # 3. CLI flag --add-markers gates marker insertion on core-only and queued routes.
    cli_proj = tmp_path / "cli_proj"
    cli_proj.mkdir()
    shutil.copy(
        SAMPLE_METHODOLOGY_PATH,
        cli_proj / "methodology.yaml",
    )
    cli_code = tmp_path / "cli_code"
    cli_code.mkdir()
    orders_py = cli_code / "orders.py"
    orders_original = "def place_order():\n    return 'ok'\n"
    orders_py.write_text(orders_original, encoding="utf-8")

    monkeypatch.setattr("src.hooks.get_plugins", lambda: [])
    monkeypatch.setattr("src.extensions.registry._registered", {})
    monkeypatch.setattr("src.extensions.registry._discovery_attempted", True)
    monkeypatch.setattr("src.cli.commands_agents.agent_runtime_present", lambda: False)
    monkeypatch.setattr(
        "src.cli.commands_agents.require_usable_model_pool", lambda *a, **kw: None
    )

    class _OrdersProvider(LLMProvider):
        def supports_tools(self):
            return False

        async def complete(
            self, messages, tools=None, temperature=0.7, max_tokens=4096
        ):
            return LLMResponse(
                content=json.dumps(
                    {
                        "elements": [
                            {
                                "aspect": "modules",
                                "element_type": "module",
                                "title": "Orders",
                                "content": "Places orders.",
                                "provenance_source": "orders.py:1",
                            }
                        ]
                    }
                )
            )

    with patch(
        "src.agents.tools._get_provider_for_project", return_value=_OrdersProvider()
    ):
        default_run = CliRunner().invoke(
            cli,
            [
                "reengineer",
                str(cli_code),
                "-p",
                str(cli_proj),
                "--phases",
                "structure",
                "--json",
            ],
            env={"SPEC_EDITOR_QUIET": "1"},
        )
        assert default_run.exit_code in (0, 2), default_run.output
        assert orders_py.read_text(encoding="utf-8") == orders_original

        consented_run = CliRunner().invoke(
            cli,
            [
                "reengineer",
                str(cli_code),
                "-p",
                str(cli_proj),
                "--phases",
                "structure",
                "--add-markers",
                "--json",
            ],
            env={"SPEC_EDITOR_QUIET": "1"},
        )
        assert consented_run.exit_code in (0, 2), consented_run.output
        orders_marked = orders_py.read_text(encoding="utf-8")
        assert "@implements" in orders_marked
        ast.parse(orders_marked)

    # Queued/plugin route forwards add_markers only when --add-markers is passed.
    queued_payloads: list[dict] = []

    def fake_system_cmd(arguments: dict) -> dict:
        cmd = arguments.get("command")
        if cmd == "worker_start":
            return {"status": "ok", "started": True}
        if cmd == "enqueue_task":
            queued_payloads.append(dict(arguments.get("payload") or {}))
            return {"status": "ok", "task_id": "t-1"}
        return {"status": "ok"}

    monkeypatch.setattr("src.cli.commands_agents.agent_runtime_present", lambda: True)
    monkeypatch.setattr(
        "src.cli.commands_agents._require_reengineer_agent", lambda *a, **kw: None
    )
    monkeypatch.setattr(
        "src.cli.commands_agents.wait_for_project_mcp", lambda *a, **kw: None
    )
    monkeypatch.setattr(
        "src.cli.commands_agents._wait_for_task",
        lambda *a, **kw: {"status": "ok", "written": [], "merged": []},
    )
    monkeypatch.setattr(
        "src.cli.commands_agents._finish_reengineer", lambda *a, **kw: None
    )

    with patch(
        "src.mcp.system_tools.handle_system_command", side_effect=fake_system_cmd
    ):
        res_without = CliRunner().invoke(
            cli,
            ["reengineer", str(cli_code), "-p", str(cli_proj), "--phases", "structure"],
            env={"SPEC_EDITOR_QUIET": "1"},
        )
        assert res_without.exit_code == 0, res_without.output
        res_with = CliRunner().invoke(
            cli,
            [
                "reengineer",
                str(cli_code),
                "-p",
                str(cli_proj),
                "--phases",
                "structure",
                "--add-markers",
            ],
            env={"SPEC_EDITOR_QUIET": "1"},
        )
        assert res_with.exit_code == 0, res_with.output

    assert len(queued_payloads) == 2
    assert "add_markers" not in queued_payloads[0]
    assert queued_payloads[1].get("add_markers") is True


@verifies("COM-2655.find_stack_items", "COM-2655")
def test_reengineer_plain_node_routes_found(tmp_path):
    """A plain Node HTTP server with three path-and-method checks yields routes found 3."""
    from src.agents.reengineer_coverage import found_counts, found_items

    code = tmp_path / "node_app"
    (code / "server").mkdir(parents=True)
    (code / "server" / "index.js").write_text(
        "const http = require('http');\n"
        "http.createServer((req, res) => {\n"
        "  const url = new URL(req.url, 'http://localhost');\n"
        "  const path = url.pathname;\n"
        "  if (path === '/api/users' && req.method === 'GET') { return res.end('ok'); }\n"
        "  if (req.method === 'POST' && path === '/api/orders') { return res.end('ok'); }\n"
        "  if (url.pathname.startsWith('/api/items/') && req.method === 'DELETE') { return res.end('ok'); }\n"
        "});\n",
        encoding="utf-8",
    )
    (code / "server" / "index.test.js").write_text(
        "if (path === '/api/ignored' && req.method === 'GET') {}\n",
        encoding="utf-8",
    )

    items = found_items(code)
    counts = found_counts(code)
    assert counts["routes"] == 3
    assert items["routes"] == ["server/index.js"] * 3


@verifies("COM-2655.find_stack_items", "COM-2655")
def test_reengineer_sql_create_table_entities_found(tmp_path):
    """Two SQL CREATE TABLE statements in migration and code files yield entities found 2."""
    from src.agents.reengineer_coverage import found_counts, found_items

    code = tmp_path / "sql_app"
    (code / "migrations").mkdir(parents=True)
    (code / "server").mkdir(parents=True)
    (code / "migrations" / "001_init.sql").write_text(
        "CREATE TABLE IF NOT EXISTS users (\n"
        "  id INTEGER PRIMARY KEY,\n"
        "  email TEXT NOT NULL\n"
        ");\n",
        encoding="utf-8",
    )
    (code / "server" / "db.js").write_text(
        "function init(db) {\n"
        "  db.exec(`CREATE TABLE orders (id TEXT PRIMARY KEY, user_id INTEGER)`);\n"
        "}\n",
        encoding="utf-8",
    )
    (code / "server" / "db.test.js").write_text(
        "db.exec('CREATE TABLE test_only (id INT)');\n",
        encoding="utf-8",
    )

    items = found_items(code)
    counts = found_counts(code)
    assert counts["entities"] == 2
    assert sorted(items["entities"]) == ["migrations/001_init.sql", "server/db.js"]


@verifies("COM-2985.format_coverage_line", "COM-2985")
def test_reengineer_coverage_line_unrecognised_stack(tmp_path):
    """An unrecognised stack reports that on the coverage line instead of zero found."""
    from src.agents.reengineer_coverage import coverage, format_coverage_line
    from src.cli.commands_agents import _coverage_text, _reengineer_outcome

    code = tmp_path / "rust_app"
    (code / "src").mkdir(parents=True)
    (code / "src" / "main.rs").write_text(
        'fn main() { println!("hello"); }\n', encoding="utf-8"
    )

    cov = coverage(code, [])
    assert cov["stack_recognised"] is False
    line = format_coverage_line(cov)
    assert "unrecognised stack" in line
    assert "0/0" not in line
    assert _coverage_text(cov) == line

    outcome = _reengineer_outcome(
        "T-1", {"status": "partial", "reason": "done", "coverage": cov}
    )
    assert "coverage (modelled/found): unrecognised stack" in outcome["message"]
    assert "routes 0/0" not in outcome["message"]
    assert "entities 0/0" not in outcome["message"]

    # Recognised stack still formats modelled/found counts normally.
    node_code = tmp_path / "node_app"
    (node_code / "server").mkdir(parents=True)
    (node_code / "server" / "index.js").write_text(
        "if (path === '/api/ping' && req.method === 'GET') {}\n",
        encoding="utf-8",
    )
    node_cov = coverage(node_code, [])
    assert node_cov["stack_recognised"] is True
    node_line = format_coverage_line(node_cov)
    assert "routes 0/1" in node_line
    assert "unrecognised stack" not in node_line


@verifies(
    "COM-2994.build_quality_gap_pass_task",
    "COM-2994.quality_metrics_progress",
    "COM-2994",
)
def test_reengineer_repeated_run_quality_gap_pass(tmp_path):
    """A repeated reengineer run on a project with coverage met and endpoints
    without entity links runs a quality-gap pass naming that gap without
    deleting existing elements, raises that metric after the pass, and stops
    when a pass leaves every E1 metric unchanged or the pass budget ends."""
    import asyncio

    from src.agents.open_core_analysis import run_open_core_reengineer
    from src.agents.reengineer_coverage import (
        build_quality_gap_pass_task,
        end_reason,
        quality_metrics_progress,
        reengineer_quality_metrics,
    )
    from src.agents.tools import system_caller
    from src.config.methodology import load_methodology
    from src.storage.models import (
        Element,
        ElementStatus,
        Provenance,
        RelationshipEntry,
    )

    # 1. Unit checks for quality_metrics_progress, build_quality_gap_pass_task, end_reason.
    base_metrics = {
        "unlinked_elements": 0,
        "graph_components": 1,
        "largest_component_share": 1.0,
        "non_field_cross_aspect_share": 1.0,
        "steps_linked_to_screen_or_endpoint": None,
        "screens_linked_to_endpoint": None,
        "endpoints_linked_to_module": 1.0,
        "endpoints_linked_to_entity": 0.0,
        "modules_linked_to_entity": 1.0,
        "code_ref_valid_share": 1.0,
        "source_files_named_share": 1.0,
        "recent_commits_named_share": None,
    }
    improved_metrics = {**base_metrics, "endpoints_linked_to_entity": 0.5}
    perfect_metrics = {**base_metrics, "endpoints_linked_to_entity": 1.0}

    assert quality_metrics_progress(base_metrics, base_metrics) is False
    assert quality_metrics_progress(base_metrics, improved_metrics) is True
    assert quality_metrics_progress(improved_metrics, base_metrics) is False
    assert (
        quality_metrics_progress(
            {**base_metrics, "unlinked_elements": 2},
            {**base_metrics, "unlinked_elements": 1},
        )
        is True
    )

    task_text = build_quality_gap_pass_task(base_metrics)
    assert "endpoints linked to an entity" in task_text
    assert "0.0%" in task_text
    assert "Delete nothing" in task_text
    assert build_quality_gap_pass_task(perfect_metrics) == ""

    assert end_reason({}, 1, 5, quality_metrics=base_metrics) == ""
    assert (
        end_reason(
            {},
            2,
            5,
            quality_metrics=improved_metrics,
            previous_quality_metrics=base_metrics,
        )
        == ""
    )
    stalled_reason = end_reason(
        {},
        3,
        5,
        quality_metrics=improved_metrics,
        previous_quality_metrics=improved_metrics,
    )
    assert stalled_reason.startswith("quality metrics: no progress,")
    assert "endpoints linked to an entity" in stalled_reason
    budget_reason = end_reason(
        {},
        5,
        5,
        quality_metrics=improved_metrics,
        previous_quality_metrics=base_metrics,
    )
    assert budget_reason.startswith("quality metrics: pass budget of 5 spent,")
    assert end_reason({}, 2, 5, quality_metrics=perfect_metrics) == "coverage met"

    # 2. End-to-end repeated run via run_open_core_reengineer.
    code = tmp_path / "code"
    code.mkdir()
    (code / "api.py").write_text(
        '@app.get("/orders")\n'
        "def list_orders():\n"
        "    return []\n\n"
        '@app.post("/orders")\n'
        "def create_order():\n"
        "    return {}\n",
        encoding="utf-8",
    )
    (code / "models.py").write_text(
        "class Order(Base):\n    id = 1\n",
        encoding="utf-8",
    )

    project = tmp_path / "project"
    project.mkdir()
    (project / "project.yaml").write_text("key: qgap\nid: qgap\n", encoding="utf-8")
    shutil.copy(
        SAMPLE_METHODOLOGY_PATH,
        project / "methodology.yaml",
    )
    methodology = load_methodology(project / "methodology.yaml")
    store = FilesystemStorage(project)

    store.write_element(
        Element(
            id="SRC-001",
            aspect="sources",
            element_type="source",
            title="Reengineer: code",
            status=ElementStatus.CONFIRMED,
            content="Source codebase",
        )
    )
    store.write_element(
        Element(
            id="MOD-001",
            aspect="modules",
            element_type="module",
            title="Orders",
            status=ElementStatus.REVIEWED,
            provenance=Provenance(
                source="api.py:1", sources=["api.py:1", "models.py:1"]
            ),
            relationships={
                "operates_on": [RelationshipEntry(target="ENT-001", role="operates_on")]
            },
            content="Orders module",
        )
    )
    store.write_element(
        Element(
            id="ENT-001",
            aspect="data_entities",
            element_type="entity",
            title="Order",
            status=ElementStatus.REVIEWED,
            provenance=Provenance(source="models.py:1", sources=["models.py:1"]),
            content="Order entity",
        )
    )
    store.write_element(
        Element(
            id="API-001",
            aspect="implementation",
            element_type="api_endpoint",
            title="GET /orders",
            status=ElementStatus.REVIEWED,
            provenance=Provenance(source="api.py:1", sources=["api.py:1"]),
            relationships={
                "implements": [RelationshipEntry(target="MOD-001", role="implements")]
            },
            content="List orders",
        )
    )
    store.write_element(
        Element(
            id="API-002",
            aspect="implementation",
            element_type="api_endpoint",
            title="POST /orders",
            status=ElementStatus.REVIEWED,
            provenance=Provenance(source="api.py:5", sources=["api.py:5"]),
            relationships={
                "implements": [RelationshipEntry(target="MOD-001", role="implements")]
            },
            content="Create order",
        )
    )

    before_elements = [store.read_element(s.id) for s in store.list_all()]
    before_ids = {e.id for e in before_elements}
    before_quality = reengineer_quality_metrics(code, before_elements)
    assert before_quality["endpoints_linked_to_entity"] == 0.0
    assert before_quality["endpoints_linked_to_module"] == 1.0
    assert before_quality["source_files_named_share"] == 1.0

    prompts: list[tuple[str, str]] = []

    async def analyst(_name, context):
        text = context["source_text"]
        phase = text.split("Model this code. Phase ")[1].split(":")[0]
        prompts.append((phase, text))
        if phase == "api":
            return {"elements": []}
        if len(prompts) == 2:
            # First quality_gaps pass links one endpoint (API-001) to ENT-001.
            res = await context["call_tool"](
                "add_relationship",
                {
                    "source_id": "ENT-001",
                    "rel_type": "tested_by",
                    "target_id": "API-001",
                },
            )
            assert res["status"] == "ok", res
            return {"elements": []}
        # Second quality_gaps pass leaves all E1 metrics unchanged -> run must stop.
        return {"elements": []}

    with system_caller(project):
        result = asyncio.run(
            run_open_core_reengineer(
                store,
                methodology,
                code,
                analyst,
                str(project),
                phases=("api",),
                max_passes=5,
            )
        )

    assert result["status"] == "ok", result
    assert result["passes"] == 3, result
    assert [p for p, _ in prompts] == ["api", "quality_gaps", "quality_gaps"]

    pass2_header = prompts[1][1].split("--- ")[0]
    assert "endpoints linked to an entity" in pass2_header
    assert "0.0%" in pass2_header
    assert "API-001" in pass2_header and "API-002" in pass2_header
    assert "Delete nothing" in pass2_header

    pass3_header = prompts[2][1].split("--- ")[0]
    assert "endpoints linked to an entity" in pass3_header
    assert "50.0%" in pass3_header
    assert "API-002" in pass3_header

    assert result["end_reason"].startswith("quality metrics: no progress,")
    assert "endpoints linked to an entity" in result["end_reason"]
    assert result["quality_metrics"]["endpoints_linked_to_entity"] == pytest.approx(0.5)

    after_elements = [store.read_element(s.id) for s in store.list_all()]
    assert before_ids <= {e.id for e in after_elements}
    after_quality = reengineer_quality_metrics(code, after_elements)
    assert after_quality["endpoints_linked_to_entity"] == pytest.approx(0.5)


@verifies(
    "COM-2992.compute_reengineer_quality",
    "COM-2992",
    "COM-2821.print_reengineer_closing",
)
def test_reengineer_quality_metrics_summary_and_journal(tmp_path, capsys):
    """compute_reengineer_quality, print_reengineer_closing and _summary_lines
    compute and print every E1 quality metric with expected values and record
    one reengineer/quality journal event containing all of them."""
    from src.agents.reengineer_coverage import (
        REENGINEER_QUALITY_KIND,
        compute_reengineer_quality,
    )
    from src.cli.commands_agents import _summary_lines, print_reengineer_closing
    from src.storage.models import Element, ElementStatus, Provenance, RelationshipEntry

    code = tmp_path / "code"
    (code / "src" / "ui").mkdir(parents=True)
    (code / "tests").mkdir(parents=True)
    (code / "src" / "orders.py").write_text("a = 1\nb = 2\nc = 3\n", encoding="utf-8")
    (code / "src" / "api.py").write_text("r = 1\ns = 2\n", encoding="utf-8")
    (code / "src" / "ui" / "Orders.tsx").write_text(
        "export const Orders = () => null;\nexport const Row = () => null;\n",
        encoding="utf-8",
    )
    (code / "src" / "unused.py").write_text("u = 1\nv = 2\n", encoding="utf-8")
    (code / "tests" / "test_orders.py").write_text("assert True\n", encoding="utf-8")
    (code / "README.md").write_text("# Demo\n", encoding="utf-8")

    def _git(*args: str) -> None:
        subprocess.run(
            ["git", "-C", str(code), *args],
            check=True,
            capture_output=True,
            text=True,
        )

    _git("init")
    _git("config", "user.email", "test@example.com")
    _git("config", "user.name", "Test User")
    _git(
        "add",
        "src/orders.py",
        "src/api.py",
        "src/ui/Orders.tsx",
        "tests/test_orders.py",
    )
    _git("commit", "-m", "modelled code")
    _git("add", "src/unused.py")
    _git("commit", "-m", "unmodelled code")
    _git("add", "README.md")
    _git("commit", "-m", "docs only")

    project = tmp_path / "project"
    project.mkdir()
    (project / "project.yaml").write_text("key: demo\nid: demo\n", encoding="utf-8")
    shutil.copy(
        SAMPLE_METHODOLOGY_PATH,
        project / "methodology.yaml",
    )
    store = FilesystemStorage(project)
    elements = [
        Element(
            id="SRC-001",
            aspect="sources",
            element_type="source",
            title="Reengineer: code",
            status=ElementStatus.CONFIRMED,
            content="Source codebase",
        ),
        Element(
            id="MOD-001",
            aspect="modules",
            element_type="module",
            title="Orders",
            status=ElementStatus.REVIEWED,
            provenance=Provenance(source="src/orders.py:1"),
            relationships={
                "operates_on": [
                    RelationshipEntry(target="ENT-001", role="operates on orders")
                ]
            },
            content="Orders module",
        ),
        Element(
            id="MOD-002",
            aspect="modules",
            element_type="module",
            title="Billing",
            status=ElementStatus.REVIEWED,
            provenance=Provenance(source="src/api.py:2"),
            content="Billing module without entity link",
        ),
        Element(
            id="ENT-001",
            aspect="data_entities",
            element_type="entity",
            title="Order",
            status=ElementStatus.REVIEWED,
            children=["FIE-001"],
            provenance=Provenance(source="src/orders.py:2"),
            content="Order entity",
        ),
        Element(
            id="FIE-001",
            aspect="data_entities",
            element_type="field",
            title="Amount",
            status=ElementStatus.REVIEWED,
            parent="ENT-001",
            provenance=Provenance(source="src/orders.py:3"),
            content="Order amount field",
        ),
        Element(
            id="END-001",
            aspect="implementation",
            element_type="api_endpoint",
            title="POST /orders",
            status=ElementStatus.REVIEWED,
            provenance=Provenance(source="src/api.py:1"),
            relationships={
                "implements": [
                    RelationshipEntry(target="MOD-001", role="implemented by orders")
                ],
                "operates_on": [
                    RelationshipEntry(target="ENT-001", role="creates order")
                ],
            },
            content="Create order endpoint",
        ),
        Element(
            id="END-002",
            aspect="implementation",
            element_type="api_endpoint",
            title="GET /billing",
            status=ElementStatus.REVIEWED,
            provenance=Provenance(source="src/api.py:2"),
            relationships={
                "implements": [
                    RelationshipEntry(target="MOD-002", role="implemented by billing")
                ]
            },
            content="Billing endpoint without entity link",
        ),
        Element(
            id="SCR-001",
            aspect="user_interface",
            element_type="screen",
            title="Orders Screen",
            status=ElementStatus.REVIEWED,
            provenance=Provenance(source="src/ui/Orders.tsx:1"),
            relationships={
                "uses": [RelationshipEntry(target="END-001", role="calls create order")]
            },
            content="Orders screen",
        ),
        Element(
            id="SCR-002",
            aspect="user_interface",
            element_type="screen",
            title="Orphan Screen",
            status=ElementStatus.REVIEWED,
            provenance=Provenance(source="src/ui/Orders.tsx:99"),
            content="Screen with no links and invalid line ref",
        ),
        Element(
            id="STP-001",
            aspect="user_scenarios",
            element_type="step",
            title="Place order",
            status=ElementStatus.REVIEWED,
            provenance=Provenance(source="src/ui/Orders.tsx:2"),
            relationships={
                "interacts_with": [
                    RelationshipEntry(target="SCR-001", role="uses orders screen")
                ]
            },
            content="Step linked to screen",
        ),
        Element(
            id="STP-002",
            aspect="user_scenarios",
            element_type="step",
            title="Review confirmation",
            status=ElementStatus.REVIEWED,
            provenance=Provenance(source="src/orders.py:1"),
            relationships={
                "follows": [
                    RelationshipEntry(target="STP-001", role="follows place order")
                ]
            },
            content="Step linked only within user_scenarios",
        ),
    ]
    for el in elements:
        store.write_element(el)

    quality = compute_reengineer_quality(code, elements)
    assert quality["total_elements"] == 10
    assert quality["elements_without_any_link"] == 1
    assert quality["graph_components"] == 3
    assert quality["largest_component_size"] == 7
    assert quality["largest_component_share"] == pytest.approx(0.7)
    assert quality["non_field_cross_aspect"] == {
        "linked": 7,
        "total": 9,
        "share": pytest.approx(7 / 9),
    }
    assert quality["steps_to_screen_or_endpoint"] == {
        "linked": 1,
        "total": 2,
        "share": 0.5,
    }
    assert quality["screens_to_endpoint"] == {"linked": 1, "total": 2, "share": 0.5}
    assert quality["endpoints_to_module"] == {"linked": 2, "total": 2, "share": 1.0}
    assert quality["endpoints_to_entity"] == {"linked": 1, "total": 2, "share": 0.5}
    assert quality["modules_to_entity"] == {"linked": 1, "total": 2, "share": 0.5}
    assert quality["valid_code_refs"] == {"valid": 9, "total": 10, "share": 0.9}
    assert quality["source_files_named"]["named"] == 3
    assert quality["source_files_named"]["total"] == 4
    assert quality["source_files_named"]["unnamed"] == 1
    assert quality["source_files_named"]["share"] == pytest.approx(0.75)
    assert quality["recent_commits_named"] == {"named": 1, "total": 2, "share": 0.5}

    print_reengineer_closing(str(code), str(project), threshold=0.5)
    closing_out = capsys.readouterr().out
    expected_lines = (
        "elements without any link: 1",
        "graph components: 3 (largest: 70%, 7 of 10)",
        "non-field elements linked to another aspect: 7 of 9 (78%)",
        "steps linked to screen or endpoint: 1 of 2 (50%)",
        "screens linked to endpoint: 1 of 2 (50%)",
        "endpoints linked to module: 2 of 2 (100%)",
        "endpoints linked to entity: 1 of 2 (50%)",
        "modules linked to entity: 1 of 2 (50%)",
        "valid code references: 9 of 10 (90%)",
        "source files named by model: 3 of 4 (75%)",
        "recent code commits named by model: 1 of 2 (50%)",
    )
    for expected in expected_lines:
        assert expected in closing_out, f"missing {expected!r} in:\n{closing_out}"

    summary_text = "\n".join(
        _summary_lines(str(project), {"code_dir": str(code), "coverage": {}})
    )
    for expected in expected_lines:
        assert expected in summary_text, f"missing {expected!r} in:\n{summary_text}"

    events = list(JournalReader(project).iter_events(kinds=[REENGINEER_QUALITY_KIND]))
    assert len(events) == 1
    payload = events[0].payload
    assert payload["total_elements"] == 10
    assert payload["elements_without_any_link"] == 1
    assert payload["graph_components"] == 3
    assert payload["largest_component_size"] == 7
    assert payload["largest_component_share"] == pytest.approx(0.7)
    assert payload["non_field_cross_aspect"] == {
        "linked": 7,
        "total": 9,
        "share": pytest.approx(7 / 9),
    }
    assert payload["steps_to_screen_or_endpoint"] == {
        "linked": 1,
        "total": 2,
        "share": 0.5,
    }
    assert payload["screens_to_endpoint"] == {"linked": 1, "total": 2, "share": 0.5}
    assert payload["endpoints_to_module"] == {"linked": 2, "total": 2, "share": 1.0}
    assert payload["endpoints_to_entity"] == {"linked": 1, "total": 2, "share": 0.5}
    assert payload["modules_to_entity"] == {"linked": 1, "total": 2, "share": 0.5}
    assert payload["valid_code_refs"] == {"valid": 9, "total": 10, "share": 0.9}
    assert payload["source_files_named"] == {
        "named": 3,
        "total": 4,
        "unnamed": 1,
        "share": pytest.approx(0.75),
    }
    assert payload["recent_commits_named"] == {"named": 1, "total": 2, "share": 0.5}


@verifies(
    "COM-2993.record_and_diff_reengineer_quality",
    "COM-2993",
    "COM-2821.print_reengineer_closing",
)
def test_reengineer_quality_metrics_diff_previous_run(tmp_path, capsys):
    """record_and_diff_reengineer_quality stores first-run E1 metrics with the
    project and a second run after linking one more endpoint to an entity prints
    every metric together with its difference to the previous run."""
    from src.agents.reengineer_coverage import (
        REENGINEER_QUALITY_HISTORY_REL,
        compute_reengineer_quality,
        record_and_diff_reengineer_quality,
    )
    from src.cli.commands_agents import print_reengineer_closing
    from src.storage.models import Element, ElementStatus, Provenance, RelationshipEntry

    code = tmp_path / "code"
    (code / "src" / "ui").mkdir(parents=True)
    (code / "src" / "orders.py").write_text("a = 1\nb = 2\nc = 3\n", encoding="utf-8")
    (code / "src" / "api.py").write_text("r = 1\ns = 2\n", encoding="utf-8")
    (code / "src" / "ui" / "Orders.tsx").write_text(
        "export const Orders = () => null;\nexport const Row = () => null;\n",
        encoding="utf-8",
    )

    project = tmp_path / "project"
    project.mkdir()
    (project / "project.yaml").write_text(
        "key: diffdemo\nid: diffdemo\n", encoding="utf-8"
    )
    shutil.copy(
        SAMPLE_METHODOLOGY_PATH,
        project / "methodology.yaml",
    )
    store = FilesystemStorage(project)
    elements = [
        Element(
            id="SRC-001",
            aspect="sources",
            element_type="source",
            title="Reengineer: code",
            status=ElementStatus.CONFIRMED,
            content="Source codebase",
        ),
        Element(
            id="MOD-001",
            aspect="modules",
            element_type="module",
            title="Orders",
            status=ElementStatus.REVIEWED,
            provenance=Provenance(source="src/orders.py:1"),
            relationships={
                "operates_on": [
                    RelationshipEntry(target="ENT-001", role="operates on orders")
                ]
            },
            content="Orders module",
        ),
        Element(
            id="MOD-002",
            aspect="modules",
            element_type="module",
            title="Billing",
            status=ElementStatus.REVIEWED,
            provenance=Provenance(source="src/api.py:2"),
            content="Billing module",
        ),
        Element(
            id="ENT-001",
            aspect="data_entities",
            element_type="entity",
            title="Order",
            status=ElementStatus.REVIEWED,
            children=["FIE-001"],
            provenance=Provenance(source="src/orders.py:2"),
            content="Order entity",
        ),
        Element(
            id="FIE-001",
            aspect="data_entities",
            element_type="field",
            title="Amount",
            status=ElementStatus.REVIEWED,
            parent="ENT-001",
            provenance=Provenance(source="src/orders.py:3"),
            content="Order amount field",
        ),
        Element(
            id="END-001",
            aspect="implementation",
            element_type="api_endpoint",
            title="POST /orders",
            status=ElementStatus.REVIEWED,
            provenance=Provenance(source="src/api.py:1"),
            relationships={
                "implements": [
                    RelationshipEntry(target="MOD-001", role="implemented by orders")
                ],
                "operates_on": [
                    RelationshipEntry(target="ENT-001", role="creates order")
                ],
            },
            content="Create order endpoint",
        ),
        Element(
            id="END-002",
            aspect="implementation",
            element_type="api_endpoint",
            title="GET /billing",
            status=ElementStatus.REVIEWED,
            provenance=Provenance(source="src/api.py:2"),
            relationships={
                "implements": [
                    RelationshipEntry(target="MOD-002", role="implemented by billing")
                ]
            },
            content="Billing endpoint without entity link",
        ),
        Element(
            id="SCR-001",
            aspect="user_interface",
            element_type="screen",
            title="Orders Screen",
            status=ElementStatus.REVIEWED,
            provenance=Provenance(source="src/ui/Orders.tsx:1"),
            relationships={
                "uses": [RelationshipEntry(target="END-001", role="calls create order")]
            },
            content="Orders screen",
        ),
        Element(
            id="SCR-002",
            aspect="user_interface",
            element_type="screen",
            title="Orphan Screen",
            status=ElementStatus.REVIEWED,
            provenance=Provenance(source="src/ui/Orders.tsx:99"),
            content="Screen with no links",
        ),
        Element(
            id="STP-001",
            aspect="user_scenarios",
            element_type="step",
            title="Place order",
            status=ElementStatus.REVIEWED,
            provenance=Provenance(source="src/ui/Orders.tsx:2"),
            relationships={
                "interacts_with": [
                    RelationshipEntry(target="SCR-001", role="uses orders screen")
                ]
            },
            content="Step linked to screen",
        ),
    ]
    for el in elements:
        store.write_element(el)

    # First run: persists E1 metrics with the project and prints without deltas.
    print_reengineer_closing(str(code), str(project), threshold=0.5)
    first_out = capsys.readouterr().out
    assert "endpoints linked to entity: 1 of 2 (50%)\n" in first_out

    history_file = project / REENGINEER_QUALITY_HISTORY_REL
    assert history_file.is_file()
    stored_first = json.loads(history_file.read_text(encoding="utf-8"))
    assert stored_first["latest"]["endpoints_to_entity"] == {
        "linked": 1,
        "total": 2,
        "share": 0.5,
    }
    assert len(stored_first["runs"]) == 1

    # Link the second endpoint (END-002) to ENT-001 and run closing again.
    end2 = store.read_element("END-002")
    end2.relationships["operates_on"] = [
        RelationshipEntry(target="ENT-001", role="reads order billing")
    ]
    store.write_element(end2)

    print_reengineer_closing(str(code), str(project), threshold=0.5)
    second_out = capsys.readouterr().out
    expected_second_lines = (
        "elements without any link: 1 (0)",
        "graph components: 2 (largest: 89%, 8 of 9) (-1, largest +22%)",
        "non-field elements linked to another aspect: 7 of 8 (88%) (0, 0%)",
        "steps linked to screen or endpoint: 1 of 1 (100%) (0, 0%)",
        "screens linked to endpoint: 1 of 2 (50%) (0, 0%)",
        "endpoints linked to module: 2 of 2 (100%) (0, 0%)",
        "endpoints linked to entity: 2 of 2 (100%) (+1, +50%)",
        "modules linked to entity: 1 of 2 (50%) (0, 0%)",
        "valid code references: 8 of 9 (89%) (0, 0%)",
        "source files named by model: 3 of 3 (100%) (0, 0%)",
        "recent code commits named by model: 0 of 0 (0%) (0, 0%)",
    )
    for expected in expected_second_lines:
        assert expected in second_out, f"missing {expected!r} in:\n{second_out}"

    stored_second = json.loads(history_file.read_text(encoding="utf-8"))
    assert stored_second["latest"]["endpoints_to_entity"] == {
        "linked": 2,
        "total": 2,
        "share": 1.0,
    }
    assert len(stored_second["runs"]) == 2

    # Direct record_and_diff_reengineer_quality check on an unchanged third run.
    third_quality = compute_reengineer_quality(
        code, [store.read_element(s.id) for s in store.list_all()]
    )
    third_recorded = record_and_diff_reengineer_quality(project, third_quality)
    assert third_recorded["previous"] == stored_second["latest"]
    assert third_recorded["diff"]["endpoints_to_entity"] == {
        "linked": 0,
        "total": 0,
        "share": 0.0,
    }
    assert third_recorded["diff"]["graph_components"] == 0


@verifies("COM-3064", "COM-3064.link_detailed_scenario_targets")
def test_reengineer_detailed_scenario_links_screens_endpoints(tmp_path):
    """Core-only behaviour phase uses e2e evidence, reports covered share, and links
    each detailed_scenario directly to the screens and endpoints its steps use."""
    import asyncio
    import shutil

    from src.agents.open_core_analysis import (
        REENGINEER_PHASES,
        link_detailed_scenario_targets,
        run_open_core_reengineer,
    )
    from src.agents.tools import system_caller
    from src.config.methodology import load_methodology
    from src.mcp.validator import validate
    from src.storage.filesystem import FilesystemStorage
    from src.storage.models import Element, ElementStatus, Provenance

    assert "end-to-end tests" in REENGINEER_PHASES["behaviour"]
    assert "variants" in REENGINEER_PHASES["behaviour"]
    assert "detailed_scenario" in REENGINEER_PHASES["behaviour"]
    assert "directly" in REENGINEER_PHASES["behaviour"]

    project = tmp_path / "proj"
    project.mkdir()
    shutil.copy(
        SAMPLE_METHODOLOGY_PATH,
        project / "methodology.yaml",
    )
    methodology = load_methodology(project / "methodology.yaml")
    storage = FilesystemStorage(project)

    code = tmp_path / "app_code"
    (code / "screens" / "checkout").mkdir(parents=True)
    (code / "server").mkdir(parents=True)
    (code / "e2e").mkdir(parents=True)

    (code / "screens" / "checkout" / "index.tsx").write_text(
        "import { useEffect } from 'react';\n"
        "export default function CheckoutScreen() {\n"
        "  useEffect(() => { fetch('/api/checkout'); }, []);\n"
        "  function submit() {\n"
        "    if (!valid) { setError('Card expired'); return; }\n"
        "    fetch('/api/checkout', { method: 'POST' });\n"
        "  }\n"
        "  return <div />;\n"
        "}\n",
        encoding="utf-8",
    )
    (code / "server" / "routes.ts").write_text(
        "app.post('/api/checkout', handleCheckout);\n",
        encoding="utf-8",
    )
    (code / "e2e" / "checkout.spec.ts").write_text(
        "test('main path checkout', async ({ page }) => {\n"
        "  await page.goto('/checkout');\n"
        "  await fetch('/api/checkout');\n"
        "});\n"
        "test('rejects checkout when card expired', async ({ page }) => {\n"
        "  await page.goto('/checkout');\n"
        "});\n",
        encoding="utf-8",
    )
    (code / "e2e" / "analytics.spec.ts").write_text(
        "test('tracks dashboard telemetry', async ({ page }) => {\n"
        "  await page.goto('/telemetry');\n"
        "});\n",
        encoding="utf-8",
    )

    storage.write_element(
        Element(
            id="SEC-001",
            aspect="user_interface",
            element_type="section",
            title="Storefront",
            status=ElementStatus.REVIEWED,
            provenance=Provenance(source="screens/checkout/index.tsx:1"),
            content="Storefront section",
        )
    )
    storage.write_element(
        Element(
            id="SCR-001",
            aspect="user_interface",
            element_type="screen",
            title="Checkout Screen",
            parent="SEC-001",
            status=ElementStatus.REVIEWED,
            provenance=Provenance(source="screens/checkout/index.tsx:2"),
            content="Checkout screen",
        )
    )
    storage.write_element(
        Element(
            id="END-001",
            aspect="implementation",
            element_type="api_endpoint",
            title="POST /api/checkout",
            status=ElementStatus.REVIEWED,
            provenance=Provenance(source="server/routes.ts:1"),
            content="Checkout endpoint",
        )
    )

    seen_prompts: list[str] = []
    reported: list[str] = []

    async def analyst(name, context):
        seen_prompts.append(context["source_text"])
        return {
            "elements": [
                {
                    "aspect": "user_scenarios",
                    "element_type": "high_level_scenario",
                    "title": "Purchasing",
                    "content": "Complete a purchase.",
                    "provenance_source": "screens/checkout/index.tsx:1",
                },
                {
                    "aspect": "user_scenarios",
                    "element_type": "detailed_scenario",
                    "title": "Checkout",
                    "parent": "Purchasing",
                    "content": "Checkout flow including expired card rule variant.",
                    "provenance_source": "screens/checkout/index.tsx:2",
                },
                {
                    "aspect": "user_scenarios",
                    "element_type": "step",
                    "title": "Submit checkout form",
                    "parent": "Checkout",
                    "content": "User submits checkout and calls POST /api/checkout.",
                    "provenance_source": "screens/checkout/index.tsx:4",
                },
            ],
            "links": [
                {
                    "source": "Submit checkout form",
                    "rel_type": "interacts_with",
                    "target": "SCR-001",
                },
                {
                    "source": "END-001",
                    "rel_type": "implements",
                    "target": "Submit checkout form",
                },
            ],
        }

    with system_caller(project):
        result = asyncio.run(
            run_open_core_reengineer(
                storage,
                methodology,
                code,
                analyst,
                str(project),
                phases=("behaviour",),
                report=reported.append,
                max_passes=1,
            )
        )

    assert result["status"] in ("ok", "partial"), result
    assert seen_prompts, "behaviour analyst was not called"
    behaviour_prompt = "\n".join(seen_prompts)
    assert "e2e/checkout.spec.ts" in behaviour_prompt
    assert "rejects checkout when card expired" in behaviour_prompt
    assert "Card expired" in behaviour_prompt
    assert "2/3" in behaviour_prompt

    e2e_report = result["e2e_tests"]
    assert e2e_report["total"] == 3
    assert e2e_report["covered"] == 2
    assert e2e_report["share"] == round(2 / 3, 4)
    assert "e2e/checkout.spec.ts" in e2e_report["covered_files"]
    assert "e2e/analytics.spec.ts" in e2e_report["uncovered_files"]
    assert any("e2e tests covered by scenarios: 2/3" in line for line in reported), (
        reported
    )

    all_elements = [storage.read_element(s.id) for s in storage.list_all()]
    dsc = next(el for el in all_elements if el.element_type == "detailed_scenario")
    step = next(el for el in all_elements if el.element_type == "step")
    ep = storage.read_element("END-001")

    # Step links are preserved.
    assert any(
        r.target == "SCR-001" for r in step.relationships.get("interacts_with", [])
    )
    assert any(r.target == step.id for r in ep.relationships.get("implements", []))

    # Detailed scenario has direct relationships to both the screen and the endpoint.
    assert any(
        r.target == "SCR-001" for r in dsc.relationships.get("interacts_with", [])
    )
    assert any(r.target == dsc.id for r in ep.relationships.get("implements", []))
    assert result["scenario_links"]["linked_count"] == 2

    # Validation passes with zero errors and re-running is idempotent.
    val_report = validate(storage, methodology, fix=False)
    assert not val_report.errors, [e.message for e in val_report.errors]
    again = link_detailed_scenario_targets(storage, methodology)
    assert again["linked_count"] == 0


@verifies("COM-3256")
def test_reengineer_incremental_changed_files_only(tmp_path, monkeypatch):
    import asyncio

    from src.agents.open_core_analysis import (
        run_incremental_reengineer,
        run_open_core_reengineer,
    )
    from src.config.methodology import load_methodology
    from src.storage.filesystem import shared_storage

    proj = tmp_path / "proj"
    proj.mkdir()
    shutil.copy(SAMPLE_METHODOLOGY_PATH, proj / "methodology.yaml")
    code = tmp_path / "code"
    code.mkdir()
    (code / "alpha.py").write_text("def alpha():\n    return 1\n", encoding="utf-8")
    (code / "beta.py").write_text("def beta():\n    return 2\n", encoding="utf-8")
    (code / "gamma.py").write_text("def gamma():\n    return 3\n", encoding="utf-8")

    storage = shared_storage(proj)
    methodology = load_methodology(proj / "methodology.yaml")

    full_sources: list[str] = []

    async def full_analyst(name: str, context: dict) -> dict:
        full_sources.append(context["source_text"])
        return {
            "elements": [
                {
                    "aspect": "modules",
                    "element_type": "module",
                    "title": "Alpha",
                    "content": "Alpha module.",
                    "provenance_source": "alpha.py:1",
                },
                {
                    "aspect": "modules",
                    "element_type": "module",
                    "title": "Beta",
                    "content": "Beta module.",
                    "provenance_source": "beta.py:1",
                },
                {
                    "aspect": "modules",
                    "element_type": "module",
                    "title": "Gamma",
                    "content": "Gamma module.",
                    "provenance_source": "gamma.py:1",
                },
            ]
        }

    from src.agents.tools import system_caller

    with system_caller(proj):
        first = asyncio.run(
            run_open_core_reengineer(
                storage,
                methodology,
                code,
                full_analyst,
                str(proj),
                phases=("structure",),
                max_passes=1,
            )
        )
    assert first["status"] in ("ok", "partial"), first
    assert len(full_sources) == 1
    assert "--- alpha.py" in full_sources[0]
    assert "--- beta.py" in full_sources[0]
    assert "--- gamma.py" in full_sources[0]

    # Modify alpha.py and delete gamma.py; beta.py is untouched.
    (code / "alpha.py").write_text("def alpha():\n    return 42\n", encoding="utf-8")
    (code / "gamma.py").unlink()

    inc_sources: list[str] = []

    async def inc_analyst(name: str, context: dict) -> dict:
        inc_sources.append(context["source_text"])
        return {
            "elements": [
                {
                    "aspect": "modules",
                    "element_type": "module",
                    "title": "Alpha",
                    "content": "Alpha module updated.",
                    "provenance_source": "alpha.py:1",
                }
            ]
        }

    with system_caller(proj):
        second = asyncio.run(
            run_incremental_reengineer(
                storage,
                methodology,
                code,
                inc_analyst,
                str(proj),
                changed_files=["alpha.py", "gamma.py"],
                phases=("structure",),
                max_passes=3,
            )
        )
    assert second["status"] in ("ok", "partial"), second
    assert second["incremental"] is True
    assert second["changed_files"] == ["alpha.py"]
    assert second["passes"] == 1
    assert len(inc_sources) == 1
    assert "--- alpha.py" in inc_sources[0]
    assert "--- beta.py" not in inc_sources[0]
    assert "--- gamma.py" not in inc_sources[0]

    elements_by_title = {
        el.title: storage.read_element(el.id)
        for el in storage.list_all()
        if el.aspect == "modules"
    }
    assert "Beta" in elements_by_title
    assert elements_by_title["Beta"].status.value != "deprecated"
    assert "Gamma" in elements_by_title
    assert elements_by_title["Gamma"].status.value == "deprecated"
    assert second["retired"] == [elements_by_title["Gamma"].id]

    # CLI --changed-files routes to run_incremental_reengineer on core-only route.
    monkeypatch.setattr("src.hooks.get_plugins", lambda: [])
    monkeypatch.setattr("src.extensions.registry._registered", {})
    monkeypatch.setattr("src.extensions.registry._discovery_attempted", True)
    monkeypatch.setattr("src.cli.commands_agents.agent_runtime_present", lambda: False)
    monkeypatch.setattr(
        "src.cli.commands_agents.require_usable_model_pool", lambda *a, **kw: None
    )

    seen_changed: list[list[str]] = []

    async def fake_inc(*args, **kwargs):
        seen_changed.append(list(args[5]))
        return {
            "status": "ok",
            "message": "",
            "written": [],
            "merged": [],
            "retired": [],
            "per_aspect": {},
            "phases_completed": ["structure"],
            "passes": 1,
            "coverage": {},
            "end_reason": "incremental update complete",
            "incremental": True,
            "changed_files": list(args[5]),
        }

    monkeypatch.setattr(
        "src.agents.open_core_analysis.run_incremental_reengineer", fake_inc
    )
    cli_res = CliRunner().invoke(
        cli,
        [
            "reengineer",
            str(code),
            "-p",
            str(proj),
            "--phases",
            "structure",
            "--changed-files",
            "alpha.py",
            "--json",
        ],
        env={"SPEC_EDITOR_QUIET": "1"},
    )
    assert cli_res.exit_code == 0, cli_res.output
    assert seen_changed == [["alpha.py"]]


@verifies("COM-3257")
def test_reengineer_phase_provider_split(tmp_path, monkeypatch):
    from src.agents.open_core_analysis import select_reengineer_phase_provider

    proj = tmp_path / "proj"
    proj.mkdir()
    shutil.copy(SAMPLE_METHODOLOGY_PATH, proj / "methodology.yaml")

    fallback_provider = object()
    monkeypatch.setattr(
        "src.agents.tools._get_provider_for_project",
        lambda path: fallback_provider,
    )

    # Without a split config, every phase falls back to the default project provider.
    assert select_reengineer_phase_provider(str(proj), "structure") is fallback_provider
    assert (
        select_reengineer_phase_provider(str(proj), "connectivity") is fallback_provider
    )

    # With a split config in local.yaml, extraction phases use extraction_model
    # and reconciliation phases use reconciliation_model.
    (proj / "local.yaml").write_text(
        "reengineer:\n"
        "  extraction_model:\n"
        "    provider: ollama\n"
        "    model: sample-small\n"
        "  reconciliation_model:\n"
        "    provider: openai\n"
        "    model: sample-strong\n",
        encoding="utf-8",
    )

    created: list[tuple[str, str, str]] = []

    def fake_create_provider(cfg, project_path=""):
        token = f"{cfg.provider}:{cfg.model}"
        created.append((cfg.provider, cfg.model, project_path))
        return token

    monkeypatch.setattr("src.config.settings.create_provider", fake_create_provider)

    for phase in ("structure", "devops", "api", "ui", "behaviour", "unnamed_files"):
        assert (
            select_reengineer_phase_provider(str(proj), phase) == "ollama:sample-small"
        )
    for phase in ("connectivity", "quality_gaps"):
        assert (
            select_reengineer_phase_provider(str(proj), phase) == "openai:sample-strong"
        )

    assert created[:2] == [
        ("ollama", "sample-small", str(proj)),
        ("ollama", "sample-small", str(proj)),
    ]
    assert created[-2:] == [
        ("openai", "sample-strong", str(proj)),
        ("openai", "sample-strong", str(proj)),
    ]

    # _reengineer_in_process routes via select_reengineer_phase_provider using context["phase"].
    code = tmp_path / "code"
    code.mkdir()
    (code / "sample.py").write_text("def sample():\n    return 1\n", encoding="utf-8")

    selected_phases: list[str] = []

    class _StubProvider:
        def supports_tools(self):
            return False

        async def complete(
            self, messages, tools=None, temperature=0.7, max_tokens=4096
        ):
            return LLMResponse(
                content=json.dumps(
                    {
                        "elements": [
                            {
                                "aspect": "modules",
                                "element_type": "module",
                                "title": "Sample",
                                "content": "Sample module.",
                                "provenance_source": "sample.py:1",
                            }
                        ]
                    }
                )
            )

    def spy_select(project_path: str, phase: str):
        selected_phases.append(phase)
        return _StubProvider()

    monkeypatch.setattr(
        "src.agents.open_core_analysis.select_reengineer_phase_provider", spy_select
    )
    monkeypatch.setattr("src.hooks.get_plugins", lambda: [])
    monkeypatch.setattr("src.extensions.registry._registered", {})
    monkeypatch.setattr("src.extensions.registry._discovery_attempted", True)
    monkeypatch.setattr("src.cli.commands_agents.agent_runtime_present", lambda: False)
    monkeypatch.setattr(
        "src.cli.commands_agents.require_usable_model_pool", lambda *a, **kw: None
    )

    res = CliRunner().invoke(
        cli,
        [
            "reengineer",
            str(code),
            "-p",
            str(proj),
            "--phases",
            "structure",
            "--json",
        ],
        env={"SPEC_EDITOR_QUIET": "1"},
    )
    assert res.exit_code in (0, 2), res.output
    assert selected_phases
    assert selected_phases[0] == "structure"


@verifies("COM-3258")
def test_measure_reengineer_and_docs_cost_multi_repo(tmp_path, monkeypatch):
    from src.cli.reengineer_cost_measurement import measure_reengineer_and_docs_cost
    from src.providers.base import LLMUsage

    def _make_repo(name: str, file_count: int, lines_per_file: int) -> Path:
        repo = tmp_path / name
        repo.mkdir()
        for idx in range(file_count):
            body = "\n".join(
                f"def fn_{idx}_{line}():\n    return {idx + line}"
                for line in range(lines_per_file)
            )
            (repo / f"mod_{idx:02d}.py").write_text(body + "\n", encoding="utf-8")
        return repo

    small_repo = _make_repo("sample_small", file_count=2, lines_per_file=5)
    medium_repo = _make_repo("sample_medium", file_count=6, lines_per_file=20)
    large_repo = _make_repo("sample_large", file_count=22, lines_per_file=55)

    class _MeteredStubProvider:
        def supports_tools(self) -> bool:
            return False

        async def complete(
            self, messages, tools=None, temperature=0.7, max_tokens=4096
        ):
            prompt_text = "\n".join(str(m.content or "") for m in messages)
            prompt_tokens = max(10, len(prompt_text) // 4)
            completion_tokens = 40
            cost_usd = round(prompt_tokens * 0.00001 + completion_tokens * 0.00003, 6)
            return LLMResponse(
                content=json.dumps(
                    {
                        "elements": [
                            {
                                "aspect": "modules",
                                "element_type": "module",
                                "title": "Core Module",
                                "content": "Extracted core module summary.",
                                "provenance_source": "mod_00.py:1",
                            }
                        ]
                    }
                ),
                usage=LLMUsage(
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    total_tokens=prompt_tokens + completion_tokens,
                ),
                cost_usd=cost_usd,
            )

    monkeypatch.setattr(
        "src.cli.reengineer_cost_measurement.select_reengineer_phase_provider",
        lambda project_path, phase: _MeteredStubProvider(),
    )

    output_file = tmp_path / "measurement_report.json"
    report = measure_reengineer_and_docs_cost(
        [small_repo, medium_repo, large_repo], output_path=output_file
    )

    assert report["repo_count"] == 3
    assert output_file.is_file()
    persisted = json.loads(output_file.read_text(encoding="utf-8"))
    assert persisted == report

    repos_by_name = {entry["repo"]: entry for entry in report["repositories"]}
    assert set(repos_by_name) == {"sample_small", "sample_medium", "sample_large"}

    assert repos_by_name["sample_small"]["size"]["size_bucket"] == "small"
    assert repos_by_name["sample_medium"]["size"]["size_bucket"] == "medium"
    assert repos_by_name["sample_large"]["size"]["size_bucket"] == "large"
    assert (
        repos_by_name["sample_small"]["size"]["file_count"]
        < repos_by_name["sample_medium"]["size"]["file_count"]
        < repos_by_name["sample_large"]["size"]["file_count"]
    )

    for name in ("sample_small", "sample_medium", "sample_large"):
        entry = repos_by_name[name]
        fp = entry["first_pass"]
        inc = entry["incremental_update"]
        docs = entry["documentation"]

        assert fp["status"] in ("ok", "partial")
        assert fp["model_calls"] >= 1
        assert fp["cost_usd"] > 0
        assert fp["total_tokens"] > 0

        assert inc["status"] in ("ok", "partial")
        assert inc["model_calls"] >= 1
        assert inc["cost_usd"] > 0
        assert inc["changed_files"] == ["mod_00.py"]
        assert inc["source_chars_sent"] < fp["source_chars_sent"]
        assert inc["cost_usd"] < fp["cost_usd"]

        srs_path = Path(docs["srs_path"])
        html_path = Path(docs["html_path"])
        assert srs_path.is_file() and docs["srs_bytes"] > 0
        assert html_path.is_file() and docs["html_bytes"] > 0
        assert "Core Module" in srs_path.read_text(encoding="utf-8")
        assert "<html" in html_path.read_text(encoding="utf-8").lower()

    assert (
        report["totals"]["first_pass_cost_usd"]
        > report["totals"]["incremental_update_cost_usd"]
    )
    assert (
        report["totals"]["first_pass_tokens"]
        > report["totals"]["incremental_update_tokens"]
    )
