""""""

import json

from click.testing import CliRunner

from src.cli.commands import cli
from src.tracing import implements_module, verifies

implements_module("COM-598")


def _tree(root):
    # The operation-event store (runtime/op_events.db) is process telemetry that
    # any command that opens the project may write, at any moment; it is not
    # something the command imports. Other files under runtime/ still count.
    return sorted(
        (str(p.relative_to(root)), p.stat().st_mtime_ns, p.stat().st_size)
        for p in root.rglob("*")
        if not p.name.startswith("op_events.db") and p != root / "runtime"
    )


def _slo(name):
    return f"apiVersion: openslo/v1\nkind: SLO\nmetadata:\n  name: {name}\n"


def _last_json(result):
    # --json prints its payload on stdout; log lines go to stderr, which
    # CliRunner's ``output`` interleaves with it.
    assert result.stdout.strip(), result.output
    return json.loads(result.stdout.strip().splitlines()[-1])


def test_cli_source_group_verbs_and_json(tmp_path):
    runner = CliRunner()
    (tmp_path / "aspects").mkdir()
    slo = tmp_path / "slo.yaml"
    slo.write_text(_slo("availability"), encoding="utf-8")
    p = str(tmp_path)
    for verb in ("add", "import", "sync", "listen", "list"):
        help_out = runner.invoke(cli, ["source", verb, "--help"])
        assert help_out.exit_code == 0, verb
        assert "-p, --path" in help_out.output, verb
        assert "--json" in help_out.output, verb
    listed = runner.invoke(cli, ["source", "list", "-p", p, "--json"])
    assert listed.exit_code == 0, listed.output
    assert isinstance(_last_json(listed), list)
    # Commands wrapped by --json emit {"ok", "output"}.
    for args in (
        ["import", "-p", p, "--format", "openslo", str(slo), "--dry-run", "--json"],
        ["sync", "-p", p, "--dry-run", "--json"],
    ):
        result = runner.invoke(cli, ["source", *args])
        payload = _last_json(result)
        assert set(payload) == {"ok", "output"}, args
        assert payload["ok"] is (result.exit_code == 0), args
        assert isinstance(payload["output"], str), args


def _oss_without_provider(monkeypatch):
    from src.agents import open_core_analysis as oca

    monkeypatch.setattr(oca, "oss_without_plugin", lambda: True)
    monkeypatch.setattr(oca, "provider_configured", lambda *_a, **_k: False)


@verifies("COM-598", note="add, import, sync, listen and list run; --json is JSON.")
def test_source_group_without_analyze(tmp_path, monkeypatch):
    """"""
    _oss_without_provider(monkeypatch)
    runner = CliRunner()
    (tmp_path / "aspects").mkdir()
    slo = tmp_path / "slo.yaml"
    slo.write_text(_slo("availability"), encoding="utf-8")
    p = str(tmp_path)

    added = runner.invoke(
        cli, ["source", "add", "-p", p, "-t", "Users must login via SSO", "--json"]
    )
    payload = _last_json(added)
    assert added.exit_code == 0 and payload["ok"] is True, added.output

    # listen runs against <path>/hooks.yaml; the watcher stands in for Telegram.
    from src.cli import commands_ingest

    watched = []

    class _Watcher:
        def __init__(self, config):
            self.config = config

        async def start(self):
            watched.append(
                (self.config.api_id, [pr.name for pr in self.config.projects])
            )

    monkeypatch.setattr(commands_ingest, "TelegramWatcher", _Watcher)
    (tmp_path / "hooks.yaml").write_text(
        "api_id: 12345\napi_hash: abc\nprojects:\n"
        "  - name: demo\n    spec_path: .\n    chats:\n      - id: 1\n",
        encoding="utf-8",
    )
    for args, expected in (
        (
            ["import", "-p", p, "--format", "openslo", str(slo), "--dry-run", "--json"],
            "would create availability",
        ),
        (["sync", "-p", p, "--dry-run", "--json"], "would pull new cards"),
        (["listen", "-p", p, "--json"], "live-"),
    ):
        result = runner.invoke(cli, ["source", *args])
        payload = _last_json(result)
        assert set(payload) == {"ok", "output"}, args
        assert result.exit_code == 0 and payload["ok"] is True, (args, result.output)
        assert expected in payload["output"], (args, payload["output"])
    assert watched == [(12345, ["demo"])]

    listed = runner.invoke(cli, ["source", "list", "-p", p, "--json"])
    assert listed.exit_code == 0, listed.output
    rows = _last_json(listed)
    assert [r["title"] for r in rows] == ["Users must login via SSO"]
    assert set(rows[0]) == {"id", "title", "status", "tags"}

    group_help = runner.invoke(cli, ["source", "--help"])
    assert group_help.exit_code == 0
    assert "analyze" not in group_help.output


@verifies("COM-598", note="there is no `source analyze` command.")
def test_source_analyze_absent():
    """"""
    runner = CliRunner()
    result = runner.invoke(cli, ["source", "analyze"])
    assert result.exit_code != 0 and "No such command" in result.output
    result = runner.invoke(cli, ["source", "analyze", "--help"])
    assert result.exit_code != 0 and "No such command" in result.output


@verifies("COM-598", note="add, import and sync with --dry-run write nothing.")
def test_source_dry_run(tmp_path, monkeypatch):
    """"""
    from src.agents import open_core_analysis as oca

    runner = CliRunner()
    (tmp_path / "aspects").mkdir()
    slo = tmp_path / "slo.yaml"
    slo.write_text(_slo("availability"), encoding="utf-8")
    p = str(tmp_path)
    started = []

    async def _start(*_a, **_k):
        started.append(True)

    monkeypatch.setattr(oca, "oss_without_plugin", lambda: True)
    monkeypatch.setattr(oca, "start_waiting_analyses", _start)
    before = _tree(tmp_path)
    for provider in (False, True):
        monkeypatch.setattr(
            oca, "provider_configured", lambda *_a, _v=provider, **_k: _v
        )
        if provider:
            # Stop before the LLM: the provider path must not start analyses.
            import src.llm.gateway as gateway

            def _no_llm(*_a, **_k):
                raise SystemExit(0)

            monkeypatch.setattr(gateway, "agent_provider", _no_llm)
        added = runner.invoke(
            cli,
            ["source", "add", "-p", p, "-t", "Users must login via SSO", "--dry-run"],
        )
        assert added.exit_code == 0, added.output
    assert started == []
    for args in (
        ["import", "-p", p, "--format", "openslo", str(slo), "--dry-run"],
        ["sync", "-p", p, "--dry-run"],
    ):
        result = runner.invoke(cli, ["source", *args])
        assert result.exit_code == 0, (args, result.output)
    assert _tree(tmp_path) == before


@verifies("COM-598", note="a channel dry run mirrors nothing into the project.")
def test_source_dry_run_channel(tmp_path, monkeypatch):
    """"""
    from src.channels.models import ChannelConfig, ChatItem
    from src.cli import commands_ingest

    (tmp_path / "aspects").mkdir()
    cfg = ChannelConfig(type="telegram", kind="chat")
    item = ChatItem(text="Users must login via SSO", message_id="1", chat_id="2")
    analyzed = []
    monkeypatch.setattr(
        commands_ingest, "_pull_channel_items", lambda *_a: (cfg, [item])
    )
    monkeypatch.setattr(
        commands_ingest, "_analyze_content", lambda *a: analyzed.append(a)
    )
    before = _tree(tmp_path)
    result = CliRunner().invoke(
        cli,
        ["source", "add", "-p", str(tmp_path), "--channel", "telegram", "--dry-run"],
    )
    assert result.exit_code == 0, result.output
    assert analyzed == []
    assert "title: Users must login via SSO" in result.output
    assert _tree(tmp_path) == before


def test_cli_source_group_old_names_removed():
    runner = CliRunner()
    for name in ("analyze", "import-openslo", "sync", "hooks"):
        result = runner.invoke(cli, [name])
        assert result.exit_code != 0 and "No such command" in result.output, name
    result = runner.invoke(cli, ["source", "analyze"])
    assert result.exit_code != 0 and "No such command" in result.output


@verifies("COM-598", note="unknown format or a file of another format is an error.")
def test_import_strict_format(tmp_path):
    """"""
    runner = CliRunner()
    (tmp_path / "aspects").mkdir()
    other = tmp_path / "other.yaml"
    other.write_text("just: a mapping\n", encoding="utf-8")
    before = _tree(tmp_path)
    unknown = runner.invoke(
        cli, ["source", "import", "--format", "csv", str(other), "-p", str(tmp_path)]
    )
    assert unknown.exit_code != 0
    wrong = runner.invoke(
        cli,
        ["source", "import", "--format", "openslo", str(other), "-p", str(tmp_path)],
    )
    assert wrong.exit_code != 0 and "not an OpenSLO file" in wrong.output
    assert _tree(tmp_path) == before


@verifies("COM-598", note="`source list` prints id, title, status, tags.")
def test_source_list(tmp_path):
    """"""
    from src.cli.commands_ingest import shared_storage
    from src.storage.models import Element, ElementStatus

    (tmp_path / "aspects").mkdir()
    shared_storage(tmp_path).write_element(
        Element(
            aspect="sources",
            element_type="source",
            id="SRC-001",
            title="Export [bold] requirements",
            status=ElementStatus.DRAFT,
            tags=["export", "reports"],
        )
    )
    runner = CliRunner()
    result = runner.invoke(cli, ["source", "list", "-p", str(tmp_path)])
    assert result.exit_code == 0, result.output
    for cell in ("SRC-001", "[bold]", "draft", "export,"):
        assert cell in result.output
    listed = runner.invoke(cli, ["source", "list", "-p", str(tmp_path), "--json"])
    assert _last_json(listed) == [
        {
            "id": "SRC-001",
            "title": "Export [bold] requirements",
            "status": "draft",
            "tags": ["export", "reports"],
        }
    ]


@verifies(
    "COM-2813",
    "COM-2813.print_source_list",
    note="a table or «no sources»; the status as its value.",
)
def test_source_list_output(tmp_path):
    """"""
    from src.cli.commands_ingest import shared_storage
    from src.storage.models import Element, ElementStatus

    (tmp_path / "aspects").mkdir()
    runner = CliRunner()
    args = ["source", "list", "-p", str(tmp_path)]
    empty = runner.invoke(cli, args)
    assert empty.exit_code == 0, empty.output
    assert "no sources" in empty.output.splitlines()
    shared_storage(tmp_path).write_element(
        Element(
            aspect="sources",
            element_type="source",
            id="SRC-001",
            title="Export",
            status=ElementStatus.DRAFT,
        )
    )
    table = runner.invoke(cli, args)
    assert table.exit_code == 0, table.output
    assert "no sources" not in table.output
    header = next(line for line in table.output.splitlines() if "status" in line)
    assert all(name in header for name in ("id", "title", "tags"))
    row = next(line for line in table.output.splitlines() if "SRC-001" in line)
    assert "Export" in row and "draft" in row and "ElementStatus" not in table.output
    listed = runner.invoke(cli, [*args, "--json"])
    assert _last_json(listed)[0]["status"] == "draft"


@verifies("COM-562")
def test_import_dry_run_lists_elements(tmp_path):
    """"""
    (tmp_path / "aspects").mkdir()
    slo = tmp_path / "slo.yaml"
    slo.write_text(
        _slo("checkout-availability") + "---\n" + _slo("search-latency"),
        encoding="utf-8",
    )
    before = _tree(tmp_path)
    result = CliRunner().invoke(
        cli, ["source", "import", str(slo), "-p", str(tmp_path), "--dry-run"]
    )
    assert result.exit_code == 0, result.output
    assert "would create checkout-availability" in result.output
    assert "would create search-latency" in result.output
    assert list((tmp_path / "aspects").rglob("*")) == []
    assert _tree(tmp_path) == before


@verifies("COM-598", note="import detects the format and refuses an unknown one.")
def test_import_detects_format(tmp_path):
    """"""
    from src.cli.commands_ingest import shared_storage

    runner = CliRunner()
    (tmp_path / "aspects").mkdir()
    slo = tmp_path / "slo.yaml"
    slo.write_text(_slo("availability"), encoding="utf-8")
    other = tmp_path / "other.yaml"
    other.write_text("just: a mapping\n", encoding="utf-8")
    broken = tmp_path / "broken.yaml"
    broken.write_text("a: [unclosed\n", encoding="utf-8")
    binary = tmp_path / "binary.yaml"
    binary.write_bytes(b"\xff\xfe\x00")
    p = str(tmp_path)
    before = _tree(tmp_path)

    preview = runner.invoke(cli, ["source", "import", str(slo), "-p", p, "--dry-run"])
    assert preview.exit_code == 0, preview.output
    for bad in (other, broken, binary):
        for extra in (["--dry-run"], []):
            refused = runner.invoke(
                cli, ["source", "import", str(bad), "-p", p, *extra]
            )
            assert refused.exit_code != 0, (bad, refused.output)
            assert "supported formats: openslo" in refused.output, bad
    assert _tree(tmp_path) == before

    imported = runner.invoke(cli, ["source", "import", str(slo), "-p", p])
    assert imported.exit_code == 0, imported.output
    metrics = shared_storage(tmp_path).list_aspect("metrics")
    assert [m.title for m in metrics] == ["availability"]
