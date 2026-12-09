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
    template = REPO / "data" / "methodologies" / "waterfall.yaml"
    shutil.copy(template, tmp_path / "methodology.yaml")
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
element = dict(aspect="modules", element_type="module", title=name, content=name)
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
    template = REPO / "data" / "methodologies" / "waterfall.yaml"
    shutil.copy(template, tmp_path / "methodology.yaml")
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
        "phase: structure",
        "phase: devops",
        "phase: api",
        "phase: ui",
        "phase: behaviour",
        "phase: api",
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
        REPO / "data" / "methodologies" / "waterfall.yaml",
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
        if phase == "api" and models_route and len(prompts) > 5:
            title, aspect, etype = ("/buy", "implementation", "api_endpoint")
        element = {"aspect": aspect, "element_type": etype, "title": title}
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
        REPO / "data" / "methodologies" / "waterfall.yaml",
        tmp_path / "methodology.yaml",
    )
    code = tmp_path / "code"
    code.mkdir()
    (code / "shop.py").write_text("def buy():\n    return 1\n", encoding="utf-8")
    (code / "Makefile").write_text("build:\n\ttrue\n", encoding="utf-8")
    (code / ".env").write_text("TOKEN=secret\n", encoding="utf-8")
    (tmp_path / "outside.py").write_text("def outside(): pass\n", encoding="utf-8")
    (code / "link.py").symlink_to(tmp_path / "outside.py")

    def write(aspect, element_type, title, parent=None):
        def arguments(results):
            found = {"aspect": aspect, "element_type": element_type, "title": title}
            if parent is not None:
                found["parent"] = results[parent]["element_id"]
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
                write("modules", "module", "Shop"),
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
    assert printed == [f"phase: {p}" for p in phases]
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
    from src.agents.reengineer_coverage import coverage

    expected = coverage(code, found, None)
    counters = ", ".join(
        f"{k} {expected['modelled'].get(k, 0)}/{v}"
        for k, v in expected["found"].items()
    )
    assert "routes" in expected["found"] and "screens" in expected["found"]
    assert f"coverage (modelled/found): {counters}" in out.output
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
        REPO / "data" / "methodologies" / "waterfall.yaml",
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
    ordered largest first; build_unnamed_files_pass_task directs a repeated run
    to name those files without deleting existing elements."""
    from src.agents.reengineer_coverage import (
        build_unnamed_files_pass_task,
        end_reason,
        find_elements_for_file,
        unnamed_source_files,
    )
    from src.storage.models import Element, ElementStatus, Provenance

    code = tmp_path / "code"
    (code / "src" / "billing").mkdir(parents=True)
    (code / "src" / "reports").mkdir(parents=True)
    (code / "src" / "alerts").mkdir(parents=True)
    (code / "src" / "utils").mkdir(parents=True)
    (code / "tests").mkdir(parents=True)
    (code / "src" / "__tests__").mkdir(parents=True)
    (code / "node_modules" / "pkg").mkdir(parents=True)

    # Named multi-file module (3 source files).
    (code / "src" / "billing" / "api.py").write_text("x = 1\n" * 40, encoding="utf-8")
    (code / "src" / "billing" / "service.py").write_text(
        "x = 2\n" * 50, encoding="utf-8"
    )
    (code / "src" / "billing" / "repo.py").write_text("x = 3\n" * 30, encoding="utf-8")

    # Unnamed non-test source files of distinct sizes (largest first: exporter, notifier, format).
    (code / "src" / "reports" / "exporter.py").write_text(
        "r = 1\n" * 400, encoding="utf-8"
    )
    (code / "src" / "alerts" / "notifier.ts").write_text(
        "export const n = 1;\n" * 45, encoding="utf-8"
    )
    (code / "src" / "utils" / "format.py").write_text("f = 1\n" * 20, encoding="utf-8")

    # Test files and skipped directories must be excluded from total/unnamed counts.
    (code / "tests" / "test_billing.py").write_text("t = 1\n" * 900, encoding="utf-8")
    (code / "src" / "alerts" / "notifier.test.ts").write_text(
        "test('n', () => {});\n" * 300, encoding="utf-8"
    )
    (code / "src" / "__tests__" / "Billing.tsx").write_text(
        "export const T = 1;\n" * 200, encoding="utf-8"
    )
    (code / "node_modules" / "pkg" / "index.js").write_text(
        "module.exports = 1;\n" * 500, encoding="utf-8"
    )
    (code / "README.md").write_text("# Docs\n" * 500, encoding="utf-8")

    project = tmp_path / "project"
    project.mkdir()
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

    before_elements = [store.read_element(s.id) for s in store.list_all()]
    report = unnamed_source_files(code, before_elements)
    assert report["total"] == 6
    assert report["named"] == 3
    assert report["unnamed"] == 3
    assert report["share"] == pytest.approx(0.5)
    assert [entry["path"] for entry in report["largest"]] == [
        "src/reports/exporter.py",
        "src/alerts/notifier.ts",
        "src/utils/format.py",
    ]
    sizes = [entry["size"] for entry in report["largest"]]
    assert sizes == sorted(sizes, reverse=True)
    assert report["unnamed_files"] == [
        "src/reports/exporter.py",
        "src/alerts/notifier.ts",
        "src/utils/format.py",
    ]
    for excluded in (
        "tests/test_billing.py",
        "src/alerts/notifier.test.ts",
        "src/__tests__/Billing.tsx",
        "node_modules/pkg/index.js",
        "README.md",
    ):
        assert excluded not in report["unnamed_files"]

    # Limit truncates largest while preserving total/unnamed counts and ordering.
    limited = unnamed_source_files(code, before_elements, limit=2)
    assert len(limited["largest"]) == 2
    assert [entry["path"] for entry in limited["largest"]] == [
        "src/reports/exporter.py",
        "src/alerts/notifier.ts",
    ]
    assert limited["unnamed"] == 3

    # Pass task names share and largest files in order and forbids deleting existing elements.
    task = build_unnamed_files_pass_task(report, limit=2)
    assert "3 of 6" in task
    assert "50.0%" in task
    assert task.index("src/reports/exporter.py") < task.index("src/alerts/notifier.ts")
    assert "+1 more" in task
    assert "Delete nothing" in task

    # Stop rule continues on progress and stops on no progress, budget spent, or 0 unnamed.
    assert end_reason({}, 1, 5, unnamed_share=report["share"]) == ""
    assert (
        end_reason(
            {},
            2,
            5,
            unnamed_share=1 / 6,
            previous_unnamed_share=report["share"],
        )
        == ""
    )
    assert end_reason(
        {},
        3,
        5,
        unnamed_share=1 / 6,
        previous_unnamed_share=1 / 6,
    ).startswith("unnamed source files: no progress")
    assert end_reason(
        {},
        2,
        2,
        unnamed_share=1 / 6,
        previous_unnamed_share=report["share"],
    ).startswith("unnamed source files: pass budget of 2 spent")

    # Repeated run pass receives the unnamed files, merges/adds elements naming them,
    # and deletes no existing element.
    full_task = build_unnamed_files_pass_task(report)
    assert "src/reports/exporter.py" in full_task
    assert "src/alerts/notifier.ts" in full_task
    assert "src/utils/format.py" in full_task

    # Merge format.py into existing Billing module and add Reporting & Alerts module.
    store.write_element(
        Element(
            id="MOD-001",
            aspect="modules",
            element_type="module",
            title="Billing",
            status=ElementStatus.REVIEWED,
            provenance=Provenance(source="src/utils/format.py:1"),
            content="Billing module with formatting helper",
        ),
        intent="update",
    )
    store.write_element(
        Element(
            id="MOD-002",
            aspect="modules",
            element_type="module",
            title="Reporting and Alerts",
            status=ElementStatus.REVIEWED,
            provenance=Provenance(
                source="src/reports/exporter.py:1",
                sources=["src/reports/exporter.py:1", "src/alerts/notifier.ts:1"],
            ),
            content="Exports reports and dispatches alerts",
        ),
        intent="create",
    )

    after_elements = [store.read_element(s.id) for s in store.list_all()]
    after_ids = {e.id for e in after_elements}
    assert {e.id for e in before_elements} <= after_ids
    assert "MOD-002" in after_ids

    after_report = unnamed_source_files(code, after_elements)
    assert after_report["total"] == 6
    assert after_report["named"] == 6
    assert after_report["unnamed"] == 0
    assert after_report["share"] == 0.0
    assert after_report["largest"] == []
    assert after_report["unnamed_files"] == []
    assert build_unnamed_files_pass_task(after_report) == ""
    assert (
        end_reason(
            {},
            2,
            5,
            unnamed_share=after_report["share"],
            previous_unnamed_share=report["share"],
        )
        == "coverage met"
    )

    # Every previously unnamed source file now resolves to its element.
    assert [
        e.id for e in find_elements_for_file("src/reports/exporter.py", after_elements)
    ] == ["MOD-002"]
    assert [
        e.id for e in find_elements_for_file("src/alerts/notifier.ts", after_elements)
    ] == ["MOD-002"]
    assert [
        e.id for e in find_elements_for_file("src/utils/format.py", after_elements)
    ] == ["MOD-001"]
    assert [
        e.id for e in find_elements_for_file("src/billing/repo.py", after_elements)
    ] == ["MOD-001"]
