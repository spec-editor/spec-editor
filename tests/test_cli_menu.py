"""Interactive CLI menu (REQ-157, REQ-158)."""

import os
import pty
import select
import sys
import time
from pathlib import Path

from click.testing import CliRunner

from src.cli import menu
from src.main import cli
from src.tracing import implements_module, verifies

implements_module("REQ-157", "REQ-158")


def test_cli_menu_no_tty():
    r = CliRunner().invoke(cli, [])
    assert r.exit_code == 0
    assert "Usage:" in r.output and "Commands:" in r.output
    usage = CliRunner().invoke(cli, ["--help"])
    assert usage.exit_code == 0 and r.output == usage.output  # usage text as before
    no_menu = CliRunner().invoke(cli, ["--no-menu"])
    assert no_menu.exit_code == 0 and no_menu.output == usage.output


def test_cli_menu_no_tty_no_menu_forced_in_tty(monkeypatch):
    """--no-menu prints the usage text even in a TTY and never opens the menu."""
    monkeypatch.setattr(menu, "is_interactive", lambda: True)
    monkeypatch.setattr(
        menu, "run_menu", lambda *a: (_ for _ in ()).throw(AssertionError)
    )
    r = CliRunner().invoke(cli, ["--no-menu"])
    assert r.exit_code == 0 and "Usage:" in r.output


def test_cli_menu_entries():
    entries = menu.build_entries(cli)
    argvs = [e.argv for e, _ in entries]
    assert ("ui",) in argvs and ("agents", "stop") in argvs
    assert ("engine",) not in argvs and ("dispatcher",) not in argvs
    for e, text in entries:
        assert text, e
        # Each entry is shown with the exact command line it stands for.
        assert menu.command_line(e) in menu.entry_text(e, text)
    assert len(argvs) == len(set(argvs))  # one entry per public command
    assert menu.entry_text(entries[argvs.index(("status",))][0], "x").endswith(
        "[spec-editor status]"
    )


def test_cli_menu_operator_absent():
    """Operator-only commands never appear in the menu."""
    argvs = [e.argv for e, _ in menu.build_entries(cli)]
    assert ("engine",) not in argvs and ("dispatcher",) not in argvs


def test_cli_menu_plugin_entries(monkeypatch):
    class _Plugin:
        def register_cli_menu_entries(self):
            return [
                {"label": "Plugin status", "argv": ["status"]},
                {"label": "Not installed", "argv": ["no-such-command"]},
            ]

    import src.hooks

    base = {e.argv for e, _ in menu.build_entries(cli)}
    monkeypatch.setattr(src.hooks, "get_plugins", lambda: [_Plugin()])
    labels = [e.label for e, _ in menu.build_entries(cli)]
    assert "Plugin status" in labels and "Not installed" not in labels
    monkeypatch.setattr(src.hooks, "get_plugins", lambda: [])
    assert {e.argv for e, _ in menu.build_entries(cli)} <= base


def test_cli_menu_fallback(monkeypatch):
    monkeypatch.setattr(
        menu, "_choose_pt", lambda *a: (_ for _ in ()).throw(RuntimeError)
    )
    monkeypatch.setattr("click.prompt", lambda *a, **k: "q")
    assert menu.choose(["a"], "h") is None


def _read_until(fd, buf, marker, count=1, timeout=30.0):
    """Read the pty into ``buf`` until ``marker`` occurs ``count`` times."""
    deadline = time.monotonic() + timeout
    while buf.count(marker) < count and time.monotonic() < deadline:
        if select.select([fd], [], [], 0.2)[0]:
            try:
                buf += os.read(fd, 4096)
            except OSError:
                break
    assert buf.count(marker) >= count, f"no {marker!r} x{count}: {buf[-1500:]!r}"
    return buf


def test_cli_menu_pty(tmp_path):
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1])}
    pid, fd = pty.fork()
    if pid == 0:
        os.chdir(tmp_path)  # no project: the menu shows the notice, status is fast
        os.execve(sys.executable, [sys.executable, "-m", "src"], env)
    try:
        out = _read_until(fd, b"", b"Project status")
        assert b"No project detected" in out
        out = _read_until(
            fd, out, b"[spec-editor status]"
        )  # entry shows its command line
        time.sleep(0.5)  # a key typed during start-up can be lost
        os.write(fd, b"\x1b[B\x1b[B\x1b[A\r")  # arrows + Enter -> entry 2, status
        out = _read_until(fd, out, b"Press Enter")
        assert b"Connectivity metrics" in out
        os.write(fd, b"\r")
        out = _read_until(fd, out, b"Project status", 2)
        time.sleep(0.3)
        os.write(fd, b"2")  # number shortcut -> status
        out = _read_until(fd, out, b"Press Enter", 2)
        assert out.count(b"Connectivity metrics") >= 2
        os.write(fd, b"\r")
        out = _read_until(fd, out, b"Project status", 3)
        time.sleep(0.3)
        deadline = time.monotonic() + 20  # leave with Esc / q; never hang the suite
        next_key, keys = 0.0, [b"\x1b", b"q"]
        while time.monotonic() < deadline:
            if os.waitpid(pid, os.WNOHANG)[0]:
                break
            if time.monotonic() >= next_key:
                next_key = time.monotonic() + 1
                try:
                    os.write(fd, keys[0] if len(keys) == 1 else keys.pop(0))
                except OSError:  # the child already closed the pty
                    pass
            if select.select([fd], [], [], 0.2)[0]:
                try:
                    out += os.read(fd, 4096)
                except OSError:
                    pass
        else:
            raise AssertionError(f"menu did not exit on Esc/q: {out[-1500:]!r}")
    except BaseException:
        try:
            os.kill(pid, 9)
            os.waitpid(pid, 0)
        except (ProcessLookupError, ChildProcessError):
            pass
        raise


def test_cli_menu_windows_fallback(monkeypatch, capsys):
    monkeypatch.setattr(menu.sys, "platform", "win32")
    monkeypatch.setattr(
        menu, "_choose_pt", lambda *a: (_ for _ in ()).throw(AssertionError)
    )
    monkeypatch.setattr("click.prompt", lambda *a, **k: "2")
    assert menu.choose(["a", "b"], "h") == 1

    # Numbered prompts list the same actions; a print-only action prints its command line.
    entries = menu.build_entries(cli)
    pick = next(i for i, (e, _) in enumerate(entries) if e.argv == ("source", "add"))
    answers = iter([str(pick + 1), "", "q"])
    monkeypatch.setattr("click.prompt", lambda *a, **k: next(answers))
    monkeypatch.setattr(
        menu.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(AssertionError)
    )
    capsys.readouterr()
    menu.run_menu(cli, None)
    text = capsys.readouterr().out
    for idx, (e, t) in enumerate(entries, 1):
        assert f"{idx:>2}. {menu.entry_text(e, t)}" in text
    assert "Command: " + menu.command_line(entries[pick][0]) in text


def test_cli_menu_entries_command_text():
    entry = next(e for e, _ in menu.build_entries(cli) if e.argv == ("source", "add"))
    assert entry.print_only
    line = menu.command_line(entry)
    assert (
        line.startswith("spec-editor source add")
        and "--file" in line
        and "--text" in line
    )


def test_cli_menu_source_add_argument():
    """The printed `source add` line names a file or text option the command really has."""
    entry = next(e for e, _ in menu.build_entries(cli) if e.argv == ("source", "add"))
    line = menu.command_line(entry)
    assert line == "spec-editor source add (--file FILE | --text TEXT)"
    help_text = CliRunner().invoke(cli, ["source", "add", "--help"]).output
    assert "--file" in help_text and "--text" in help_text


def test_cli_menu_return_to_menu(monkeypatch):
    """A run-in-terminal action returns to the menu; the UI takes over and does not return."""
    entries = menu.build_entries(cli)
    argvs = [e.argv for e, _ in entries]
    status, ui = argvs.index(("status",)), argvs.index(("ui",))
    shown, ran = [], []
    picks = iter([status, None])
    monkeypatch.setattr(
        menu, "choose", lambda items, header: shown.append(1) or next(picks)
    )
    monkeypatch.setattr(
        menu.subprocess, "run", lambda argv, **k: ran.append(tuple(argv[3:]))
    )
    monkeypatch.setattr("click.prompt", lambda *a, **k: "")
    menu.run_menu(cli, None)
    assert ran == [("status",)] and len(shown) == 2  # menu shown again after status

    shown.clear(), ran.clear()
    picks = iter([ui, status])
    menu.run_menu(cli, None)
    assert (
        ran == [("ui",)] and len(shown) == 1
    )  # UI takes over; the menu is not shown again


@verifies("COM-2552.apply_setting", note="coding slots set to 6 through the menu.")
def test_settings_slots_persist(tmp_path, monkeypatch):
    """"""
    from src.agents.role_alias import canonical_role_keys
    from src.config.layered_settings import read_project_settings
    from src.config.settings_model import list_settings, read_setting_origin

    path = "delivery.workers.coding.count"
    index = [r["path"] for r in list_settings(tmp_path)].index(path)
    picks = iter([index, None])
    monkeypatch.setattr(menu, "choose", lambda items, header: next(picks))
    monkeypatch.setattr("click.prompt", lambda *a, **k: "6")
    menu.settings_menu(str(tmp_path))
    assert "count: 6" in (tmp_path / "local.yaml").read_text()
    row = read_setting_origin(tmp_path, path, env={})
    assert row["value"] == 6 and row["origin"] == "local.yaml"
    # A restarted loop reads delivery.workers.<role>.count of local.yaml afresh.
    workers = read_project_settings(tmp_path)["delivery"]["workers"]
    started = canonical_role_keys(
        workers, source="delivery.workers", project_path=tmp_path
    )
    assert started["coding"]["count"] == 6


@verifies(
    "COM-2552.apply_setting",
    note="a port in use is refused with the reason; local.yaml stays byte-identical.",
)
def test_settings_port_in_use_refused(tmp_path, capsys, monkeypatch):
    """"""
    import socket

    local = tmp_path / "local.yaml"
    local.write_bytes(b"# mine\nmcp:\n  port: 8123\n")
    before = local.read_bytes()
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen()
        busy = s.getsockname()[1]
        picks = iter([0, None])
        monkeypatch.setattr(menu, "choose", lambda items, header: next(picks))
        monkeypatch.setattr("click.prompt", lambda *a, **k: str(busy))
        menu.settings_menu(str(tmp_path))
    out = capsys.readouterr().out
    assert (
        menu.M_SETTINGS_REFUSED.format(reason=f"port {busy} is already in use") in out
    )
    assert local.read_bytes() == before


@verifies(
    "COM-2552.read_setting_origin",
    note="origin shown per row, restart notice names the process.",
)
def test_settings_origin_and_restart_notice(tmp_path, capsys, monkeypatch):
    import socket

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        free = s.getsockname()[1]
    picks, shown = iter([0, None]), []
    monkeypatch.setattr(
        menu, "choose", lambda items, header: shown.append(items) or next(picks)
    )
    monkeypatch.setattr("click.prompt", lambda *a, **k: str(free))
    menu.settings_menu(str(tmp_path))
    out = capsys.readouterr().out
    assert shown[0][0].endswith("(default)") and shown[1][0].endswith("(local.yaml)")
    assert "takes effect after restart of: ui" in out


def test_cli_menu_settings_entry():
    entries = menu.build_entries(cli)
    argvs = [e.argv for e, _ in entries]
    assert menu.SETTINGS_ARGV in argvs
    for hidden in ("view", "demo", "export", "diff", "mcp"):
        assert (hidden,) not in argvs


def test_settings_shared_model_with_system_screen(tmp_path):
    from src.mcp.system_tools import handle_system_command

    pp = str(tmp_path)
    ok = handle_system_command(
        {
            "command": "apply_setting",
            "project_path": pp,
            "path": "gates.x.mode",
            "value": "off",
        }
    )
    assert ok["status"] == "ok" and ok["applied"]
    rows = handle_system_command({"command": "list_settings", "project_path": pp})[
        "settings"
    ]
    assert {
        "path": "gates.x.mode",
        "value": "off",
        "origin": "local.yaml",
        "group": "gates",
    } in rows
    bad = handle_system_command(
        {
            "command": "apply_setting",
            "project_path": pp,
            "path": "gates.x.mode",
            "value": "no",
        }
    )
    assert bad["status"] == "refused"


@verifies("COM-2552.open_settings_menu", note="the sub-menu lists every group.")
def test_settings_submenu_groups(tmp_path, monkeypatch):
    """"""
    from src.config.settings_model import GATES, PROVIDERS, ROLES

    shown = []
    monkeypatch.setattr(menu, "choose", lambda items, header: shown.append(items))
    menu.settings_menu(str(tmp_path))
    text = "\n".join(shown[0])
    for heading in menu.M_SETTINGS_GROUPS.values():
        assert f"{heading}:\n" in text
    for role in ROLES:
        for path in (
            f"roles.{role}.llm.model",
            f"roles.{role}.llm.effort",
            f"delivery.workers.{role}.count",
        ):
            assert f"{path} = " in text
    assert (
        "server.port = 3080  (default)" in text and "mcp.port = 8001  (default)" in text
    )
    assert "delivery.blue_promotion.min_interval_minutes = 10.0  (default)" in text
    for gate in GATES:
        assert f"gates.{gate}.mode = blocking  (default)" in text
    for provider in PROVIDERS:
        assert f"{provider}: login, status, limits" in text
        assert f"{provider}: MCP setup" in text
    assert (
        "chatgpt-subscription: login, status, limits  [spec-editor account login"
        in text
    )


@verifies(
    "COM-2552.read_setting_origin",
    "COM-2552.apply_setting",
    note="the CLI and the web System screen share one settings model.",
)
def test_same_settings_both_surfaces(tmp_path):
    """"""
    import yaml

    from src.config.settings_model import (
        apply_setting,
        list_settings,
        read_setting_origin,
    )
    from src.mcp.system_tools import handle_system_command

    pp = str(tmp_path)

    def web_rows():
        reply = handle_system_command({"command": "list_settings", "project_path": pp})
        assert reply["status"] == "ok"
        return {r["path"]: r for r in reply["settings"]}

    def cli_rows():
        return {
            r["path"]: read_setting_origin(pp, r["path"]) for r in list_settings(pp)
        }

    web = web_rows()
    assert set(web) == set(cli_rows())
    for path, row in cli_rows().items():
        assert (web[path]["value"], web[path]["origin"]) == (
            row["value"],
            row["origin"],
        )

    path = "delivery.workers.coding.count"
    assert apply_setting(pp, path, 4)["origin"] == "local.yaml"
    local = yaml.safe_load((tmp_path / "local.yaml").read_text())
    assert local["delivery"]["workers"]["coding"]["count"] == 4
    web = web_rows()
    assert web[path]["value"] == 4 and web[path]["origin"] == "local.yaml"
    assert set(web) == set(cli_rows())


@verifies(
    "COM-2552.apply_setting",
    note="a refused change (port in use) names the reason; local.yaml byte-identical.",
)
def test_settings_refused_leaves_file_identical(tmp_path):
    """"""
    import socket

    import pytest

    from src.config.settings_model import SettingRefusedError, apply_setting

    local = tmp_path / "local.yaml"
    apply_setting(tmp_path, "delivery.workers.coding.count", 3)
    before = local.read_bytes()
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen()
        busy = s.getsockname()[1]
        with pytest.raises(SettingRefusedError) as refused:
            apply_setting(tmp_path, "mcp.port", busy)
    assert str(refused.value) == f"port {busy} is already in use"
    assert local.read_bytes() == before
    with pytest.raises(SettingRefusedError, match="slots cannot be negative"):
        apply_setting(tmp_path, "delivery.workers.coding.count", -1)
    assert local.read_bytes() == before
