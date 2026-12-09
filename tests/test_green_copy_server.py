"""Green-copy MCP server behaviour ("""

from __future__ import annotations

from src.journal import store
from src.journal.models import JournalEvent
from src.mcp import server
from src.tracing import implements_module

implements_module("COM-308", note=").")


def test_copy_green_no_engine_no_managers(monkeypatch):
    """A green copy starts no plugin services (engine sweep, workers, promotion)."""
    started = []

    class _Svc:
        name = "svc"

        def start(self):
            started.append(1)

    class _Plugin:
        def register_services(self, ctx):
            return [_Svc()]

    monkeypatch.setattr("src.hooks.get_plugins", lambda: [_Plugin()])
    monkeypatch.setattr(server, "_load_local_yaml_dict", lambda p: {})
    server._ACTIVE_PLUGIN_SERVICES.clear()

    monkeypatch.setenv("SPEC_EDITOR_COPY", "green")
    server._start_plugin_services("/tmp/x", object(), "http", True)
    assert started == []
    assert server._ACTIVE_PLUGIN_SERVICES == []

    monkeypatch.delenv("SPEC_EDITOR_COPY")
    server._start_plugin_services("/tmp/x", object(), "http", True)
    assert started == [1]
    server._ACTIVE_PLUGIN_SERVICES.clear()


def test_copy_green_no_ops_tick_capabilities_and_journal_tag(monkeypatch, tmp_path):
    """Green copy is reported in capabilities and tags journal writes."""
    monkeypatch.setenv("SPEC_EDITOR_COPY", "green")
    assert server._build_capabilities_payload(None)["core"]["copy"] == "green"
    ev = store.append_event(
        tmp_path, JournalEvent(seq=1, ts="2026-01-01T00:00:00.000Z", kind="task/done")
    )
    assert ev.payload["copy"] == "green"
    monkeypatch.delenv("SPEC_EDITOR_COPY")
    assert server._build_capabilities_payload(None)["core"]["copy"] == "blue"


def test_copy_green_mcp_command_does_not_switch_to_the_blue_copy(monkeypatch, tmp_path):
    """The green stand's server keeps the deployed tree's code: no blue re-exec."""
    from click.testing import CliRunner

    from src.cli import commands_ingest

    asked: list[str] = []
    started: list[dict] = []

    def _extension(name):
        asked.append(name)
        raise LookupError(name)

    monkeypatch.setattr("src.extensions.registry.get_extension", _extension)
    monkeypatch.setattr("src.modules.validate_module_choices", lambda proj: None)
    monkeypatch.setattr(server, "mcp_server", lambda **kwargs: started.append(kwargs))
    args = ["-p", str(tmp_path), "--transport", "http", "--port", "1"]

    monkeypatch.setenv("SPEC_EDITOR_COPY", "green")
    result = CliRunner().invoke(commands_ingest.mcp, args)
    assert result.exit_code == 0, result.output
    assert asked == [] and len(started) == 1

    monkeypatch.delenv("SPEC_EDITOR_COPY")
    CliRunner().invoke(commands_ingest.mcp, args)
    assert asked == ["delivery"]


def test_take_store_ownership_blue_start(tmp_path):
    (tmp_path / "runtime").mkdir(exist_ok=True)
    store.owner_path(tmp_path).write_text("1")
    store.take_store_ownership(tmp_path)
    assert store.journal_owner_pid(tmp_path) == __import__("os").getpid()


def test_stamp_copy_process_role(monkeypatch):
    ev = JournalEvent(seq=1, ts="2026-01-01T00:00:00.000Z", kind="task/done")
    monkeypatch.delenv("SPEC_EDITOR_COPY", raising=False)
    monkeypatch.delenv("SPEC_EDITOR_ROLE", raising=False)
    assert store.stamp_copy(ev).payload["copy"] == "blue"
    monkeypatch.setenv("SPEC_EDITOR_ROLE", "loop")
    assert store.stamp_copy(ev).payload["copy"] == "loop"
    monkeypatch.setenv("SPEC_EDITOR_COPY", "green")
    monkeypatch.setenv("SPEC_EDITOR_REVISION", "abcdef0123456789")
    assert store.stamp_copy(ev).payload["copy"] == "green:abcdef012345"
