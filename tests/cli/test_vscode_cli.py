"""Tests for ``spec-editor vscode install|status`` (COM-1342, COM-1343, COM-1156)."""

from types import SimpleNamespace

from click.testing import CliRunner

from src.cli import commands_init, commands_vscode
from src.cli.commands_vscode import vscode_group


def _fake_run(calls, listing=""):
    def run(cmd, **kw):
        calls.append(cmd)
        out = listing if "--list-extensions" in cmd else ""
        return SimpleNamespace(returncode=0, stdout=out, stderr="")

    return run


def test_vscode_install_without_code_names_manual_path(monkeypatch):
    monkeypatch.setattr(commands_vscode.shutil, "which", lambda _: None)
    res = CliRunner().invoke(vscode_group, ["install"])
    assert res.exit_code != 0
    assert "Extensions view" in res.output


def test_vscode_install_vsix_and_upgrade_force(monkeypatch, tmp_path):
    vsix = tmp_path / "spec-editor-vscode-1.2.3.vsix"
    vsix.write_text("x")
    monkeypatch.setattr(commands_vscode.shutil, "which", lambda _: "/bin/code")
    calls: list = []
    monkeypatch.setattr(commands_vscode.subprocess, "run", _fake_run(calls))
    res = CliRunner().invoke(vscode_group, ["install", "--vsix", str(vsix)])
    assert res.exit_code == 0, res.output
    assert any("--install-extension" in c and "--force" not in c for c in calls)

    calls.clear()
    old = f"{commands_vscode.EXTENSION_ID}@1.0.0\n"
    monkeypatch.setattr(commands_vscode.subprocess, "run", _fake_run(calls, old))
    res = CliRunner().invoke(vscode_group, ["install", "--vsix", str(vsix)])
    assert res.exit_code == 0, res.output
    assert any("--force" in c for c in calls)


def test_vscode_install_same_version_noop(monkeypatch, tmp_path):
    vsix = tmp_path / "spec-editor-vscode-1.2.3.vsix"
    vsix.write_text("x")
    monkeypatch.setattr(commands_vscode.shutil, "which", lambda _: "/bin/code")
    calls: list = []
    cur = f"{commands_vscode.EXTENSION_ID}@1.2.3\n"
    monkeypatch.setattr(commands_vscode.subprocess, "run", _fake_run(calls, cur))
    res = CliRunner().invoke(vscode_group, ["install", "--vsix", str(vsix)])
    assert res.exit_code == 0
    assert "already installed" in res.output
    assert not any("--install-extension" in c for c in calls)


def test_vscode_status(monkeypatch):
    monkeypatch.setattr(commands_vscode.shutil, "which", lambda _: "/bin/code")
    cur = f"{commands_vscode.EXTENSION_ID}@1.2.3\n"
    monkeypatch.setattr(commands_vscode.subprocess, "run", _fake_run([], cur))
    res = CliRunner().invoke(vscode_group, ["status"])
    assert res.exit_code == 0
    assert "1.2.3" in res.output


def test_vscode_status_not_installed(monkeypatch):
    monkeypatch.setattr(commands_vscode.shutil, "which", lambda _: "/bin/code")
    monkeypatch.setattr(commands_vscode.subprocess, "run", _fake_run([], ""))
    res = CliRunner().invoke(vscode_group, ["status"])
    assert "not installed" in res.output


def test_init_offer_vscode_only_names_existing_command():
    from src.cli.commands import cli

    src = open(commands_init.__file__).read()
    assert "install-vscode" not in src
    assert "vscode" in cli.commands
    assert "install" in cli.commands["vscode"].commands


def test_init_table_commands_registered():
    from src.cli.commands import cli

    assert {"install", "status"} <= set(cli.commands["vscode"].commands)


def test_find_vsix_checks_wheel_share_and_normalizes_version(monkeypatch, tmp_path):
    share = tmp_path / "prefix" / "share" / "spec-editor"
    share.mkdir(parents=True)
    older = share / "spec-editor-vscode-1.4.0.vsix"
    current = share / "spec-editor-vscode-2.0.0.vsix"
    older.write_text("old")
    current.write_text("cur")

    monkeypatch.setattr(commands_vscode, "_ROOT", tmp_path / "empty_root")
    monkeypatch.setattr(commands_vscode, "_EXT_DIR", tmp_path / "empty_ext")
    monkeypatch.setattr(commands_vscode.sys, "prefix", str(tmp_path / "prefix"))
    monkeypatch.setattr(
        commands_vscode.sysconfig, "get_path", lambda name: str(tmp_path / "prefix")
    )
    import src

    monkeypatch.setattr(src, "__version__", "2.0")

    assert commands_vscode._find_vsix() == current


def test_offer_vscode_install_prompts_install_upgrade_and_skips(monkeypatch, tmp_path):
    vsix = tmp_path / "spec-editor-vscode-2.0.0.vsix"
    vsix.write_text("vsix")

    # 1. code unavailable -> silent skip without prompt
    monkeypatch.setattr(commands_init, "_check_code_available", lambda: False)
    calls: list = []
    monkeypatch.setattr(
        commands_init.click,
        "confirm",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("unexpected confirm")),
    )
    commands_init._offer_vscode_install()

    # 2. code available, no vsix -> silent skip without prompt
    monkeypatch.setattr(commands_init, "_check_code_available", lambda: True)
    monkeypatch.setattr(commands_vscode, "_find_vsix", lambda: None)
    commands_init._offer_vscode_install()

    # 3. already installed at 2.0.0 -> silent skip without prompt
    monkeypatch.setattr(commands_vscode, "_find_vsix", lambda: vsix)
    monkeypatch.setattr(
        commands_vscode.subprocess,
        "run",
        _fake_run(calls, f"{commands_vscode.EXTENSION_ID}@2.0.0\n"),
    )
    commands_init._offer_vscode_install()

    # 4. not installed yet -> confirm and install without --force
    monkeypatch.setattr(commands_vscode.shutil, "which", lambda _: "/bin/code")
    monkeypatch.setattr(commands_vscode.subprocess, "run", _fake_run(calls, ""))
    prompts: list[str] = []
    monkeypatch.setattr(
        commands_init.click,
        "confirm",
        lambda msg, default=True: prompts.append(msg) or True,
    )
    commands_init._offer_vscode_install()
    assert prompts[-1].strip() == "Install the Spec Editor VS Code extension?"
    assert any(
        "--install-extension" in c and str(vsix) in c and "--force" not in c
        for c in calls
    )

    # 5. older version installed -> confirm upgrade and pass --force
    calls.clear()
    monkeypatch.setattr(
        commands_vscode.subprocess,
        "run",
        _fake_run(calls, f"{commands_vscode.EXTENSION_ID}@1.4.0\n"),
    )
    commands_init._offer_vscode_install()
    assert "Upgrade the Spec Editor VS Code extension (1.4.0 -> 2.0.0)?" in prompts[-1]
    assert any("--install-extension" in c and "--force" in c for c in calls)
