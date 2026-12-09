""""""

import json
import os
import subprocess
from io import BytesIO
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from src.cli import commands_ui, frontend_bundle
from src.cli.commands import cli
from src.cli.frontend_bundle import ENV_VAR, locate_frontend_bundle
from src.tracing import implements_module, verifies

implements_module("COM-1341", note="@implements COM-1340")


@pytest.fixture
def checkout(tmp_path, monkeypatch, request):
    frontend = tmp_path / "packages" / "frontend"
    frontend.mkdir(parents=True)
    (frontend / "package.json").write_text("{}")
    git = tmp_path / ".git"
    if getattr(request, "param", "directory") == "file":
        git.write_text("gitdir: /worktrees/frontend")
    else:
        git.mkdir()
    monkeypatch.delenv(ENV_VAR, raising=False)
    monkeypatch.setattr(frontend_bundle, "_PACKAGED", tmp_path / "absent")
    monkeypatch.setattr(frontend_bundle, "_CHECKOUT", frontend / "out")
    return frontend / "out"


def _serve_ui(tmp_path, monkeypatch):
    """Exercise CLI bundle selection and the real HTTP handler without a socket."""
    response = BytesIO()

    class Server:
        def __init__(self, addr, handler):
            self.server_address = addr
            self.handler = handler

        def serve_forever(self):
            connection = SimpleNamespace(
                makefile=lambda *args: BytesIO(b"GET / HTTP/1.0\r\n\r\n"),
                sendall=response.write,
            )
            self.handler(connection, ("127.0.0.1", 0), self)
            raise KeyboardInterrupt

        def server_close(self):
            pass

    monkeypatch.setattr(commands_ui, "ThreadingHTTPServer", Server)
    monkeypatch.setattr(commands_ui, "_find_mcp", lambda project: 41234)
    result = CliRunner().invoke(
        cli, ["ui", "--no-open", "--port", "3999", "-p", str(tmp_path)]
    )
    return result, response.getvalue()


def test_ui_command_frontend_bundle_env_override(tmp_path, monkeypatch):
    (tmp_path / "index.html").write_text("<html></html>")
    monkeypatch.setenv(ENV_VAR, str(tmp_path))
    assert locate_frontend_bundle() == tmp_path


def test_ui_command_frontend_bundle_missing(tmp_path, monkeypatch):
    monkeypatch.setenv(ENV_VAR, str(tmp_path))
    monkeypatch.setattr("src.cli.frontend_bundle._PACKAGED", tmp_path / "a")
    frontend = tmp_path / "packages" / "frontend"
    frontend.mkdir(parents=True)
    (frontend / "package.json").write_text("{}")
    monkeypatch.setattr(frontend_bundle, "_CHECKOUT", frontend / "out")
    monkeypatch.setattr(frontend_bundle.shutil, "which", lambda name: "/npm")

    def unexpected_npm(*args, **kwargs):
        pytest.fail("A copied tree must never run npm, even without a bundle")

    monkeypatch.setattr(frontend_bundle.subprocess, "run", unexpected_npm)
    res = CliRunner().invoke(cli, ["ui", "--no-open", "-p", str(tmp_path)])
    assert res.exit_code != 0 and "No built frontend" in res.output


@pytest.mark.parametrize("tree", ["installed", "copied", "override"])
@verifies("COM-1340", note="@implements COM-1341")
def test_ui_command_serves_shipped_bundle_without_npm(tmp_path, monkeypatch, tree):
    """"""
    frontend = tmp_path / "packages" / "frontend"
    source = frontend / "src"
    source.mkdir(parents=True)
    (source / "index.tsx").write_text("newer source")
    (frontend / "package.json").write_text("{}")
    (tmp_path / ".blue-revision.json").write_text('{"revision":"newer"}')
    packaged = tmp_path / "src" / "ui" / "frontend_dist"
    bundle = {
        "installed": packaged,
        "copied": frontend / "out",
        "override": tmp_path / "export",
    }[tree]
    bundle.mkdir(parents=True)
    (bundle / "index.html").write_text("<html><head></head>shipped</html>")
    os.utime(bundle / "index.html", (1, 1))
    monkeypatch.delenv(ENV_VAR, raising=False)
    if tree == "override":
        monkeypatch.setenv(ENV_VAR, str(bundle))
        (tmp_path / ".git").mkdir()
    monkeypatch.setattr(frontend_bundle, "_PACKAGED", packaged)
    monkeypatch.setattr(frontend_bundle, "_CHECKOUT", frontend / "out")

    def unexpected_npm(*args, **kwargs):
        pytest.fail("Shipped bundles must never run npm")

    monkeypatch.setattr(frontend_bundle.subprocess, "run", unexpected_npm)
    monkeypatch.setattr(frontend_bundle.shutil, "which", unexpected_npm)
    result, response = _serve_ui(tmp_path, monkeypatch)
    assert result.exit_code == 0, result.output
    assert "Warning:" not in result.output
    assert response.startswith(b"HTTP/1.0 200 OK") and b"shipped" in response


@pytest.mark.parametrize(
    "failure", ["missing-npm", "npm-exit", "npm-oserror", "unchanged-export"]
)
@verifies("COM-1340", note="@implements COM-1341")
def test_ui_command_serves_existing_bundle_after_rebuild_failure(
    tmp_path, monkeypatch, checkout, failure
):
    """"""
    bundle = checkout
    bundle.mkdir()
    (bundle / "index.html").write_text("<html><head></head>existing</html>")
    os.utime(bundle / "index.html", (1, 1))
    monkeypatch.setattr(
        frontend_bundle.shutil,
        "which",
        lambda name: None if failure == "missing-npm" else "/npm",
    )
    calls = []

    def build(cmd, **kwargs):
        calls.append(cmd)
        if failure == "npm-exit":
            raise subprocess.CalledProcessError(1, cmd)
        if failure == "npm-oserror":
            raise OSError("npm could not start")

    monkeypatch.setattr(frontend_bundle.subprocess, "run", build)
    result, response = _serve_ui(tmp_path, monkeypatch)
    assert result.exit_code == 0, result.output
    assert "Warning:" in result.output and "existing frontend bundle" in result.output
    assert "http://127.0.0.1:3999" in result.output
    assert response.startswith(b"HTTP/1.0 200 OK") and b"existing" in response
    assert calls == ([] if failure == "missing-npm" else [["npm", "run", "export"]])


@pytest.mark.parametrize("build_fails", [False, True], ids=["success", "failure"])
@verifies("COM-1340", note="@implements COM-1341")
def test_ui_command_builds_missing_checkout_bundle(
    tmp_path, monkeypatch, checkout, build_fails
):
    """"""
    monkeypatch.setattr(frontend_bundle.shutil, "which", lambda name: "/npm")
    calls = []

    def build(cmd, **kwargs):
        calls.append(cmd)
        if build_fails:
            raise subprocess.CalledProcessError(1, cmd)
        checkout.mkdir()
        (checkout / "index.html").write_text("<html><head></head>built</html>")

    monkeypatch.setattr(frontend_bundle.subprocess, "run", build)
    result, response = _serve_ui(tmp_path, monkeypatch)
    assert calls == [["npm", "run", "export"]]
    if build_fails:
        assert result.exit_code == 1 and "Could not build" in result.output
        assert response == b""
    else:
        assert result.exit_code == 0, result.output
        assert response.startswith(b"HTTP/1.0 200 OK") and b"built" in response


@verifies("COM-1340", note="@implements COM-1341")
def test_ui_command_errors_when_failed_rebuild_leaves_no_bundle(
    tmp_path, monkeypatch, checkout
):
    """"""
    checkout.mkdir()
    index = checkout / "index.html"
    index.write_text("old")
    os.utime(index, (1, 1))
    monkeypatch.setattr(frontend_bundle.shutil, "which", lambda name: "/npm")

    def build(cmd, **kwargs):
        index.unlink()
        raise subprocess.CalledProcessError(1, cmd)

    monkeypatch.setattr(frontend_bundle.subprocess, "run", build)
    result, response = _serve_ui(tmp_path, monkeypatch)
    assert result.exit_code == 1 and "Could not build" in result.output
    assert response == b""


@pytest.mark.parametrize("checkout", ["directory", "file"], indirect=True)
def test_ui_command_rebuilds_stale_bundle_as_static_export(monkeypatch, checkout):
    bundle = checkout
    bundle.mkdir()
    (bundle / "index.html").write_text("old")
    os.utime(bundle / "index.html", (1, 1))
    monkeypatch.setattr(frontend_bundle.shutil, "which", lambda name: "/npm")
    commands = []

    def build(cmd, **kwargs):
        commands.append(cmd)
        (bundle / "index.html").write_text("fresh")

    monkeypatch.setattr(frontend_bundle.subprocess, "run", build)
    frontend_bundle.ensure_fresh_bundle(bundle)
    assert commands == [["npm", "run", "export"]]
    assert (bundle / "index.html").read_text() == "fresh"


@pytest.mark.parametrize("exported_revision", ["old-snapshot", None])
def test_pinned_ui_rebuilds_a_recent_export_of_another_revision(
    tmp_path, monkeypatch, checkout, exported_revision
):
    """REQ-218: copied export mtimes must not hide a different build ID."""
    from src.cli import frontend_bundle

    frontend = tmp_path / "packages" / "frontend"
    bundle = frontend / "out"
    bundle.mkdir(parents=True)
    marker = tmp_path / ".blue-revision.json"
    marker.write_text(json.dumps({"revision": "promoted-snapshot"}))
    index = bundle / "index.html"
    index.write_text(json.dumps({"buildId": exported_revision}))
    monkeypatch.setattr(frontend_bundle, "_CHECKOUT", bundle)
    monkeypatch.setattr(frontend_bundle.shutil, "which", lambda name: "/npm")
    monkeypatch.setenv("SPEC_NEXT_BUILD_ID", "inherited-wrong-build")
    builds = []

    def build(cmd, **kwargs):
        builds.append(kwargs["env"]["SPEC_NEXT_BUILD_ID"])
        index.write_text(json.dumps({"buildId": "promoted-snapshot"}))
        os.utime(index, (index.stat().st_atime, index.stat().st_mtime + 1))

    monkeypatch.setattr(frontend_bundle.subprocess, "run", build)
    frontend_bundle.ensure_fresh_bundle(bundle)
    frontend_bundle.ensure_fresh_bundle(bundle)
    assert builds == ["promoted-snapshot"]


def test_pinned_ui_warns_for_an_export_that_still_names_another_revision(
    tmp_path, monkeypatch, checkout, capsys
):
    """REQ-218: successful npm exit alone is not proof of a fresh pinned export."""
    from src.cli import frontend_bundle

    bundle = tmp_path / "packages" / "frontend" / "out"
    bundle.mkdir(parents=True)
    (tmp_path / ".blue-revision.json").write_text(json.dumps({"revision": "promoted"}))
    index = bundle / "index.html"
    index.write_text('{"buildId":"old"}')
    monkeypatch.setattr(frontend_bundle, "_CHECKOUT", bundle)
    monkeypatch.setattr(frontend_bundle.shutil, "which", lambda name: "/npm")

    def build(*args, **kwargs):
        os.utime(index, (index.stat().st_atime, index.stat().st_mtime + 1))

    monkeypatch.setattr(frontend_bundle.subprocess, "run", build)
    frontend_bundle.ensure_fresh_bundle(bundle)
    warning = capsys.readouterr().err
    assert "Warning:" in warning and "revision promoted" in warning
    assert "existing frontend bundle" in warning


def test_pinned_ui_can_build_without_copied_node_modules(tmp_path, monkeypatch):
    """REQ-218: promoted snapshots exclude the build dependencies."""
    from src.cli import frontend_bundle

    frontend = tmp_path / "packages" / "frontend"
    e2e = tmp_path / "packages" / "e2e"
    for package in (frontend, e2e):
        package.mkdir(parents=True)
        (package / "package-lock.json").write_text("{}")
    (tmp_path / ".blue-revision.json").write_text(json.dumps({"revision": "promoted"}))
    calls = []

    def run(cmd, **kwargs):
        calls.append((cmd, kwargs["cwd"], kwargs["env"]["SPEC_NEXT_BUILD_ID"]))
        if cmd == ["npm", "ci"]:
            (kwargs["cwd"] / "node_modules").mkdir()

    monkeypatch.setattr(frontend_bundle.subprocess, "run", run)
    frontend_bundle._run_export(frontend)
    frontend_bundle._run_export(frontend)
    assert calls == [
        (["npm", "ci"], e2e, "promoted"),
        (["npm", "ci"], frontend, "promoted"),
        (["npm", "run", "export"], frontend, "promoted"),
        (["npm", "run", "export"], frontend, "promoted"),
    ]


@verifies("COM-1341", note="a fresh pip install serves src/ui/frontend_dist.")
def test_locate_frontend_bundle_prefers_installed_wheel_over_checkout(
    tmp_path, monkeypatch
):
    """"""
    packaged, checkout = tmp_path / "frontend_dist", tmp_path / "out"
    for d in (packaged, checkout):
        d.mkdir()
        (d / "index.html").write_text("<html></html>")
    monkeypatch.delenv(ENV_VAR, raising=False)
    monkeypatch.setattr("src.cli.frontend_bundle._PACKAGED", packaged)
    monkeypatch.setattr("src.cli.frontend_bundle._CHECKOUT", checkout)
    assert locate_frontend_bundle() == packaged


@verifies("COM-1341", note="no clone, no npm: the packaged build is found.")
def test_locate_frontend_bundle_wheel_without_checkout_or_npm(tmp_path, monkeypatch):
    """"""
    packaged = tmp_path / "frontend_dist"
    packaged.mkdir()
    (packaged / "index.html").write_text("<html></html>")
    monkeypatch.delenv(ENV_VAR, raising=False)
    monkeypatch.setattr("src.cli.frontend_bundle._PACKAGED", packaged)
    monkeypatch.setattr("src.cli.frontend_bundle._CHECKOUT", tmp_path / "absent")
    assert locate_frontend_bundle() == packaged
