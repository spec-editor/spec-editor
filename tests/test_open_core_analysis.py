"""Open-core analysis run and tools (COM-1950, COM-1951)."""

import asyncio
from pathlib import Path
from types import SimpleNamespace

from src.agents import open_core_analysis as oca
from src.agents.tools import get_tool_definitions
from src.tracing import verifies


class _Storage:
    def __init__(self, ids=()):
        self.ids = set(ids)

    def exists(self, i):
        return i in self.ids

    def list_all(self):
        return [SimpleNamespace(id=i, title=i, status="") for i in self.ids]

    def read_element(self, i):
        return SimpleNamespace(id=i, title=i, content="text")


@verifies("COM-1951", note="exercise core tools independently of installed plugins.")
def test_tools_listed_without_plugin(monkeypatch):
    """"""
    monkeypatch.setattr("src.hooks.get_plugins", lambda: [])
    names = {t.name for t in get_tool_definitions(writable=True)}
    assert {
        "check_analysis_doc",
        "notify_analysts_confirmed",
        "request_helper",
    } <= names
    h = oca.build_analysis_handlers(_Storage(), "")
    assert h["request_helper"](role="ui", task="x")["status"] == "ok"
    assert h["notify_analysts_confirmed"]()["status"] == "ok"
    assert h["check_analysis_doc"](doc={"elements": []})["ok"] is True


def test_check_analysis_doc_lists_violations():
    doc = {
        "elements": [{"title": "A"}],
        "links": [{"source": "A", "rel_type": "r", "target": "X-1"}],
    }
    res = oca.check_analysis_doc(_Storage(), doc)
    assert not res["ok"] and len(res["violations"]) >= 3


def test_consensus_keeps_majority_and_asks_about_minority():
    el = {"aspect": "a", "element_type": "t", "title": "Shared"}
    odd = {"aspect": "a", "element_type": "t", "title": "Odd"}
    merged, qs = oca._consensus(
        {"1": {"elements": [el, odd]}, "2": {"elements": [el]}, "3": {"elements": [el]}}
    )
    assert [e["title"] for e in merged["elements"]] == ["Shared"]
    assert len(qs) == 1 and "Odd" in qs[0]["question"]


def test_run_rejects_all_invalid(monkeypatch):
    async def bad(name, ctx):
        return {"elements": [{"title": "only"}]}

    res = asyncio.run(
        oca.run_open_core_analysis(_Storage({"SRC-1"}), None, "SRC-1", bad)
    )
    assert res["status"] == "error" and len(res["rejected"]) == 3


def test_code_index_tools_absent_from_oss_tools_list():
    """The code index tools are registered only by the plugin (COM-1950, COM-1951)."""
    plugin_only = {
        "search_code",
        "read_file",
        "search_symbol",
        "code_at",
        "get_context_for_file",
        "annotate_code",
        "read_lints",
        "search_semantic",
    }
    for writable in (False, True):
        names = {t.name for t in get_tool_definitions(writable=writable)}
        assert not names & plugin_only


@verifies("COM-2391", note="the MCP tool starts the same analysis.")
def test_mcp_tool(monkeypatch):
    """"""
    calls = []

    async def fake_run(storage, methodology, source_id, run_analyst, project_path=""):
        calls.append(source_id)
        return {"status": "ok"}

    monkeypatch.setattr(oca, "run_open_core_analysis", fake_run)
    monkeypatch.setattr(
        "src.agents.tools._get_provider_for_project", lambda p="": object()
    )
    assert "start_open_core_analysis" not in oca.list_analysis_tools()
    st = _Storage({"SRC-1"})
    assert (
        asyncio.run(oca.start_open_core_analysis(st, None, "SRC-1"))["status"] == "ok"
    )
    res = asyncio.run(oca.start_open_core_analysis(st, None, "NOPE"))
    assert res["status"] == "error" and "unknown source id" in res["message"]
    assert calls == ["SRC-1"]


@verifies("COM-2451", note="agents start/stop/status/slots cover the open-core roles.")
def test_agents_open_core_roles(monkeypatch, tmp_path):
    """"""
    import json

    from click.testing import CliRunner

    from src.cli import commands_agents  # noqa: F401
    from src.cli.commands import cli

    monkeypatch.setenv("SPEC_EDITOR_PROFILE", "oss")
    monkeypatch.setattr(
        "src.cli.commands_agents.commercial_plugin_present", lambda: False
    )
    run = CliRunner()
    p = ["-p", str(tmp_path)]
    stop = run.invoke(cli, ["agents", "stop", "--role", "analyst-1", *p])
    assert stop.exit_code == 0, stop.output
    out = run.invoke(cli, ["agents", "status", "--json", *p])
    roles = json.loads(out.output[out.output.index("{") :])["roles"]
    assert roles["analyst-1"]["slots"]["total"] == 0
    assert roles["analyst-2"]["slots"]["total"] == 1
    slots = run.invoke(cli, ["agents", "slots", "--json", *p])
    assert json.loads(slots.output[slots.output.index("{") :])["analyst-2"] == "0/1"
    assert run.invoke(cli, ["agents", "start", *p]).exit_code == 0
    last = run.invoke(cli, ["agents", "status", "--json", *p]).output
    roles = json.loads(last[last.index("{") :])["roles"]
    assert roles["analyst-1"]["state"] == "running"


@verifies("COM-2450", note="no provider: source waits, told once; provider: started.")
def test_waiting_analysis_reported_once_then_started(monkeypatch, tmp_path):
    """"""
    from src.storage.filesystem import FilesystemStorage
    from src.storage.models import Element, ElementStatus

    storage = FilesystemStorage(tmp_path)
    el = Element(
        aspect="sources",
        element_type="source",
        id="",
        title="t",
        content="c",
        status=ElementStatus.DRAFT,
        attributes={},
    )
    storage.write_element(el, id_prefix="SRC", actor="t")
    msg = oca.report_waiting_analysis(storage, str(tmp_path), [el.id])
    assert "provider is connected" in msg
    assert oca.waiting_sources(storage) == [el.id]
    calls = []

    async def fake_run(storage, methodology, source_id, run_analyst, project_path=""):
        calls.append(source_id)
        return {"status": "ok"}

    monkeypatch.setattr(oca, "run_open_core_analysis", fake_run)
    monkeypatch.setattr(
        "src.agents.tools._get_provider_for_project", lambda p="": object()
    )
    assert asyncio.run(oca.start_waiting_analyses(storage, None, str(tmp_path))) == []
    (tmp_path / "local.yaml").write_text("llm: {provider: openai, model: m}\n")
    asyncio.run(oca.start_waiting_analyses(storage, None, str(tmp_path)))
    assert calls == [el.id] and oca.waiting_sources(storage) == []


@verifies("COM-2450", note="no provider: source stays unanalysed, Inbox and")
def test_no_provider_waiting_message(monkeypatch, tmp_path):
    """
    `source add` say once that analysis starts when a provider is connected;
    connecting a provider starts the waiting source."""
    from click.testing import CliRunner

    from src.agents.questions import QuestionList
    from src.cli.commands import cli
    from src.storage.filesystem import shared_storage

    for var in ("SPEC_EDITOR__AGENT_1__PROVIDER",):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("SPEC_EDITOR_PROFILE", "oss")
    monkeypatch.setattr("src.hooks.get_plugins", lambda: [])

    run = CliRunner()
    first = run.invoke(
        cli, ["source", "add", "-p", str(tmp_path), "-t", "Users must login"]
    )
    assert first.exit_code == 0, first.output
    assert "provider is connected" in first.output
    second = run.invoke(
        cli, ["source", "add", "-p", str(tmp_path), "-t", "Users must export"]
    )
    assert second.exit_code == 0, second.output

    storage = shared_storage(tmp_path)
    waiting = oca.waiting_sources(storage)
    assert len(waiting) == 2
    inbox = [
        q
        for q in QuestionList(tmp_path).list_open()
        if oca.WAITING_MESSAGE in q.question
    ]
    assert len(inbox) == 1

    calls = []

    async def fake_run(storage, methodology, source_id, run_analyst, project_path=""):
        calls.append(source_id)
        return {"status": "ok"}

    monkeypatch.setattr(oca, "run_open_core_analysis", fake_run)
    monkeypatch.setattr(
        "src.agents.tools._get_provider_for_project", lambda p="": object()
    )
    (tmp_path / "local.yaml").write_text("llm: {provider: openai, model: m}\n")
    asyncio.run(oca.start_waiting_analyses(storage, None, str(tmp_path)))
    assert sorted(calls) == sorted(waiting)
    assert oca.waiting_sources(storage) == []


@verifies("COM-2451", note="under oss agents start/stop turn the analyst roles")
def test_agents_roles_open_core(monkeypatch, tmp_path):
    """
    on and off; agents status and slots list them with counts."""
    import json

    from click.testing import CliRunner

    from src.cli import commands_agents  # noqa: F401
    from src.cli.commands import cli

    monkeypatch.setenv("SPEC_EDITOR_PROFILE", "oss")
    monkeypatch.setattr(
        "src.cli.commands_agents.commercial_plugin_present", lambda: False
    )
    run = CliRunner()
    p = ["-p", str(tmp_path)]

    def _json(args):
        res = run.invoke(cli, args)
        assert res.exit_code == 0, res.output
        return json.loads(res.output[res.output.index("{") :])

    assert run.invoke(cli, ["agents", "stop", *p]).exit_code == 0
    roles = _json(["agents", "status", "--json", *p])["roles"]
    analysts = [r for r in roles if r.startswith("analyst")]
    assert analysts
    assert all(roles[r]["slots"]["total"] == 0 for r in analysts)

    assert (
        run.invoke(cli, ["agents", "start", "--role", "analyst-1", *p]).exit_code == 0
    )
    roles = _json(["agents", "status", "--json", *p])["roles"]
    assert roles["analyst-1"]["state"] == "running"
    assert roles["analyst-1"]["slots"]["total"] == 1
    slots = _json(["agents", "slots", "--json", *p])
    assert slots["analyst-1"].endswith("/1")
    assert slots["analyst-2"].endswith("/0") or "analyst-2" not in slots


@verifies(
    "COM-2391", note="a source written to storage starts the analysis on its own."
)
def test_auto_start_only_oss_without_plugin_with_provider(monkeypatch):
    started = []
    monkeypatch.setattr(oca, "oss_without_plugin", lambda: True)
    monkeypatch.setattr(oca, "provider_configured", lambda p="": False)
    assert oca.auto_start_analysis(_Storage({"SRC-1"}), "SRC-1", "") is False
    monkeypatch.setattr(oca, "provider_configured", lambda p="": True)
    monkeypatch.setattr(
        oca, "start_open_core_analysis", lambda *a, **k: _done(started, a)
    )
    monkeypatch.setattr(oca, "_set_analysis_state", lambda *a: None)
    monkeypatch.setattr("src.config.methodology.load_methodology", lambda p: None)
    import threading

    assert oca.auto_start_analysis(_Storage({"SRC-1"}), "SRC-1", "") is True
    for t in threading.enumerate():
        if t.name.startswith("open-core-analysis-"):
            t.join(5)
    assert started and started[0][2] == "SRC-1"
    monkeypatch.setattr(oca, "oss_without_plugin", lambda: False)
    assert oca.auto_start_analysis(_Storage({"SRC-1"}), "SRC-1", "") is False


async def _done(started, args):
    started.append(args)
    return {"status": "ok"}


class _StubProvider:
    """A provider whose every analyst answers with the same one-element doc."""

    def __init__(self):
        self.calls = 0

    async def complete(self, messages, **kwargs):
        self.calls += 1
        doc = {
            "elements": [
                {
                    "aspect": "implementation",
                    "element_type": "code_artifact",
                    "title": "Users can log in",
                    "content": "login",
                }
            ]
        }
        import json

        return SimpleNamespace(content=json.dumps(doc))


def _new_source(storage, title="t"):
    from src.storage.models import Element, ElementStatus

    el = Element(
        aspect="sources",
        element_type="source",
        id="",
        title=title,
        content="Users must log in",
        status=ElementStatus.DRAFT,
        attributes={},
    )
    return storage.write_element(el, id_prefix="SRC", actor="t")


def _join_analysis():
    import threading

    for t in threading.enumerate():
        if t.name.startswith("open-core-analysis-"):
            t.join(30)


def _stub_oss(monkeypatch, tmp_path, provider, plugins=()):
    monkeypatch.setenv("SPEC_EDITOR_PROFILE", "oss")
    monkeypatch.setattr("src.hooks.get_plugins", lambda: list(plugins))
    (tmp_path / "local.yaml").write_text("llm: {provider: openai, model: m}\n")
    monkeypatch.setattr(
        "src.agents.tools._get_provider_for_project", lambda p="": provider
    )
    from src.config.methodology import load_methodology

    method = load_methodology(
        Path(__file__).resolve().parents[1] / "data/methodologies/waterfall.yaml"
    )
    monkeypatch.setattr("src.config.methodology.load_methodology", lambda p: method)


@verifies(
    "COM-2391", note="stub provider: a source write is analysed with no extra command."
)
def test_auto_start_stub_provider(monkeypatch, tmp_path):
    from src.storage.filesystem import FilesystemStorage

    provider = _StubProvider()
    _stub_oss(monkeypatch, tmp_path, provider)
    storage = FilesystemStorage(tmp_path)
    res = _new_source(storage)
    _join_analysis()
    assert provider.calls == len(oca.DEFAULT_ANALYSTS)
    titles = [e.title for e in storage.list_all()]
    assert "Users can log in" in titles
    made = [e for e in storage.list_all() if e.title == "Users can log in"]
    assert made and res.element_id in (made[0].derived_from or [])


@verifies(
    "COM-2391", note="with the plugin loaded run_open_core_analysis does not start."
)
def test_plugin_takes_over(monkeypatch, tmp_path):
    from src.storage.filesystem import FilesystemStorage

    provider = _StubProvider()
    _stub_oss(monkeypatch, tmp_path, provider, plugins=[object()])
    started = []

    async def fake_run(*a, **k):
        started.append(a)
        return {"status": "ok"}

    monkeypatch.setattr(oca, "run_open_core_analysis", fake_run)
    storage = FilesystemStorage(tmp_path)
    _new_source(storage)
    assert oca.auto_start_analysis(storage, "SRC-1", str(tmp_path)) is False
    _join_analysis()
    assert started == [] and provider.calls == 0
    assert "Users can log in" not in [e.title for e in storage.list_all()]


@verifies(
    "COM-2391",
    "COM-2873",
    note="source add defers analysis; channel, web UI and MCP writes start it.",
)
def test_intake_paths_start(monkeypatch, tmp_path):
    from click.testing import CliRunner

    from src.cli.commands import cli
    from src.storage.filesystem import shared_storage

    provider = _StubProvider()
    _stub_oss(monkeypatch, tmp_path, provider)
    started = []
    monkeypatch.setattr(
        oca,
        "auto_start_analysis",
        lambda st, sid, pp="": (
            False if oca._AUTO_START_OFF.get() else started.append(sid) or True
        ),
    )

    res = CliRunner().invoke(
        cli, ["source", "add", "-p", str(tmp_path), "-t", "From CLI"]
    )
    assert res.exit_code == 0, res.output
    storage = shared_storage(tmp_path)
    assert started == []

    from src.agents.tools import system_caller, write_element_tool
    from src.config.methodology import load_methodology

    with system_caller(tmp_path):
        mcp = asyncio.run(
            write_element_tool(
                storage,
                load_methodology(None),
                aspect="sources",
                element_type="source",
                title="From MCP",
                content="c",
                intent="create",
                project_path=str(tmp_path),
            )
        )
    assert mcp.get("status") == "ok", mcp
    assert len(started) == 1  # MCP write path

    from src.storage.models import Element, ElementStatus

    for actor in ("channel", "web-ui"):  # channels and the web UI write the same way
        el = Element(
            aspect="sources",
            element_type="source",
            id="",
            title=f"From {actor}",
            content="c",
            status=ElementStatus.DRAFT,
            attributes={},
        )
        storage.write_element(el, id_prefix="SRC", actor=actor)
    assert len(started) == 3


@verifies(
    "COM-2391",
    note="no provider: the source stays unanalysed and is told once; a provider starts it.",
)
def test_no_provider_waits(monkeypatch, tmp_path):
    from click.testing import CliRunner

    from src.agents.questions import QuestionList
    from src.cli.commands import cli
    from src.storage.filesystem import shared_storage

    monkeypatch.delenv("SPEC_EDITOR__AGENT_1__PROVIDER", raising=False)
    monkeypatch.setenv("SPEC_EDITOR_PROFILE", "oss")
    monkeypatch.setattr("src.hooks.get_plugins", lambda: [])
    started = []
    monkeypatch.setattr(
        oca, "start_open_core_analysis", lambda *a, **k: _done(started, a)
    )

    run = CliRunner()
    for title in ("Users must login", "Users must export"):
        res = run.invoke(cli, ["source", "add", "-p", str(tmp_path), "-t", title])
        assert res.exit_code == 0, res.output
        assert "provider is connected" in res.output

    storage = shared_storage(tmp_path)
    waiting = oca.waiting_sources(storage)
    assert len(waiting) == 2 and started == []  # nothing analysed
    inbox = [
        q
        for q in QuestionList(tmp_path).list_open()
        if oca.WAITING_MESSAGE in q.question
    ]
    assert len(inbox) == 1  # said once

    (tmp_path / "local.yaml").write_text("llm: {provider: openai, model: m}\n")
    asyncio.run(oca.start_waiting_analyses(storage, None, str(tmp_path)))
    assert sorted(a[2] for a in started) == sorted(waiting)


@verifies(
    "COM-2391",
    note="agents start/stop/status cover the analyst roles; no source analyze command.; "
    "agents start/stop/status under the oss profile.",
)
def test_agents_commands_cover_analysts(monkeypatch, tmp_path):
    """"""
    import json

    from click.testing import CliRunner

    from src.cli.commands import cli

    monkeypatch.setenv("SPEC_EDITOR_PROFILE", "oss")
    monkeypatch.setattr("src.hooks.get_plugins", lambda: [])
    monkeypatch.setattr(
        "src.cli.commands_agents.commercial_plugin_present", lambda: False
    )
    run = CliRunner()

    def status():
        res = run.invoke(cli, ["agents", "status", "--json", "-p", str(tmp_path)])
        assert res.exit_code == 0, res.output
        return json.loads(res.output.strip().splitlines()[-1])

    assert status()["count"] == len(oca.OPEN_CORE_ROLES)
    res = run.invoke(cli, ["agents", "stop", "-p", str(tmp_path)])
    assert res.exit_code == 0, res.output
    off = status()
    assert off["count"] == 0 and off["running"] == []
    res = run.invoke(
        cli, ["agents", "start", "--role", "analyst-1", "-p", str(tmp_path)]
    )
    assert res.exit_code == 0, res.output
    assert status()["running"] == ["analyst-1"]
    res = run.invoke(cli, ["agents", "start", "-p", str(tmp_path)])
    assert res.exit_code == 0, res.output
    assert status()["count"] == len(oca.OPEN_CORE_ROLES)
    plain = run.invoke(cli, ["agents", "status", "-p", str(tmp_path)])
    assert "analyst-1" in plain.output and "running roles: 4" in plain.output
    assert run.invoke(cli, ["source", "analyze"]).exit_code != 0  # no such command
