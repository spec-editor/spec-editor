"""COM-2853: self-update against a local package index and a local git repository."""

import http.client
import json
import os
import subprocess
import sys
import threading
import venv
import zipfile
from functools import partial
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest
from click.testing import CliRunner

from src.cli import commands_ui
from src.cli.commands import cli
from src.services import release_check, self_update
from src.services.web_update import SESSION_HEADER, WebUpdate
from src.tracing import verifies

WORKS = ""
BROKEN = "raise ImportError('broken release')\n"

#: An in-tree build backend with no requirements, so pip builds the tree offline.
BACKEND = """\
import pathlib, zipfile

def _wheel(directory, editable):
    root = pathlib.Path.cwd()
    version = (root / "VERSION").read_text().strip()
    info = f"spec_editor-{version}.dist-info/"
    files = {
        info + "METADATA": f"Metadata-Version: 2.1\\nName: spec-editor\\nVersion: {version}\\n",
        info + "WHEEL": "Wheel-Version: 1.0\\nRoot-Is-Purelib: true\\nTag: py3-none-any\\n",
    }
    if editable:
        files["__spec_editor.pth"] = str(root) + "\\n"
    files[info + "RECORD"] = "".join(f"{n},,\\n" for n in [*files, info + "RECORD"])
    name = f"spec_editor-{version}-py3-none-any.whl"
    with zipfile.ZipFile(pathlib.Path(directory) / name, "w") as wheel:
        for path, text in files.items():
            wheel.writestr(path, text)
    return name

def build_wheel(wheel_directory, config_settings=None, metadata_directory=None):
    return _wheel(wheel_directory, False)

def build_editable(wheel_directory, config_settings=None, metadata_directory=None):
    return _wheel(wheel_directory, True)
"""


def _wheel(index: Path, version: str, main: str) -> None:
    info = f"spec_editor-{version}.dist-info/"
    files = {
        "src/__init__.py": f"__version__ = {version!r}\n",
        "src/main.py": main,
        info
        + "METADATA": f"Metadata-Version: 2.1\nName: spec-editor\nVersion: {version}\n",
        info
        + "WHEEL": "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
    }
    files[info + "RECORD"] = "".join(f"{n},,\n" for n in [*files, info + "RECORD"])
    with zipfile.ZipFile(index / f"spec_editor-{version}-py3-none-any.whl", "w") as z:
        for path, text in files.items():
            z.writestr(path, text)


@pytest.fixture(autouse=True)
def release(tmp_path, monkeypatch):
    """Installed 2.0, a fake release index naming 2.0.1, and no real index."""
    monkeypatch.setenv("SPEC_EDITOR_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("SPEC_EDITOR_RELEASE_CHECK", raising=False)
    monkeypatch.setenv("PIP_NO_INDEX", "1")
    monkeypatch.setenv("PIP_CONFIG_FILE", os.devnull)
    monkeypatch.setattr(release_check, "__version__", "2.0")
    answer = json.dumps({"releases": {"2.0.1": [{"yanked": False}]}}).encode()
    monkeypatch.setattr(release_check, "_fetch_index", lambda: answer)
    monkeypatch.setattr(
        release_check, "_start_refresh", release_check.refresh_release_cache
    )
    monkeypatch.setattr(self_update, "in_container", lambda: False)


def _venv(path: Path) -> self_update.Install:
    venv.create(path, with_pip=True, symlinks=os.name != "nt")
    scripts = "Scripts" if os.name == "nt" else "bin"
    return self_update.Install("pip", path, python=str(path / scripts / "python"))


def _sh(*command: str) -> str:
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    done = subprocess.run(command, capture_output=True, text=True, env=env)
    assert done.returncode == 0, f"{command}: {done.stdout}{done.stderr}"
    return done.stdout.strip()


def _reported(install: self_update.Install) -> str:
    """What a new process of the installation reports."""
    code = "import src, src.main; print(src.__version__)"
    return _sh(install.python, "-P", "-c", code)


@pytest.fixture
def package(tmp_path, monkeypatch):
    """A virtual environment with 2.0 and a local index; call to publish 2.0.1."""
    index = tmp_path / "index"
    index.mkdir()
    monkeypatch.setenv("PIP_FIND_LINKS", str(index))
    _wheel(index, "2.0", WORKS)
    install = _venv(tmp_path / "env")
    _sh(install.python, "-m", "pip", "install", "spec-editor==2.0")
    monkeypatch.setattr(self_update, "detect_install", lambda: install)

    def publish(main: str = WORKS) -> self_update.Install:
        _wheel(index, "2.0.1", main)
        return install

    return publish


@verifies("COM-2853")
def test_update_command_installs_the_new_version(package, tmp_path):
    install = package()
    result = CliRunner().invoke(cli, ["update", "-p", str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert "spec-editor is now 2.0.1" in result.output
    assert _reported(install) == "2.0.1"


@verifies("COM-2853")
def test_broken_release_leaves_the_previous_version(package, tmp_path):
    install = package(BROKEN)
    result = CliRunner().invoke(cli, ["update", "-p", str(tmp_path)])
    assert result.exit_code == 1, result.output
    assert "spec-editor 2.0 stays installed" in result.output
    assert _reported(install) == "2.0"


@verifies("COM-2853")
def test_only_the_found_version_is_installed(package):
    install = package()
    assert self_update.apply_update("2.0.2").status == "refused"
    assert _reported(install) == "2.0"


@pytest.mark.parametrize("case", ["container", "read-only", "wide-bind"])
@verifies("COM-2853")
def test_impossible_update_only_shows_commands(case, tmp_path, monkeypatch):
    if case == "container":
        monkeypatch.setattr(self_update, "in_container", lambda: True)
    elif case == "read-only":
        monkeypatch.setattr(self_update.os, "access", lambda *args: False)
    else:
        monkeypatch.setattr(self_update, "server_hosts", lambda project: ["0.0.0.0"])
    monkeypatch.setattr(self_update, "_run", lambda *args: pytest.fail("ran"))
    result = self_update.apply_update(
        "2.0.1", project_path=tmp_path, install=self_update.Install("pip", tmp_path)
    )
    assert result.status == "refused"
    assert "spec-editor==2.0.1" in result.commands[0]


def _commit(tree: Path, version: str, main: str) -> None:
    (tree / "VERSION").write_text(version)
    (tree / "src" / "main.py").write_text(main)
    _sh("git", "-C", str(tree), "add", "-A")
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    _sh("git", "-C", str(tree), *identity, "commit", "-qm", version)
    _sh("git", "-C", str(tree), "tag", f"v{version}")


@pytest.fixture
def repository(tmp_path):
    """An editable install of a clone at v2.0; call to release v2.0.1 upstream."""
    upstream = tmp_path / "upstream"
    (upstream / "src").mkdir(parents=True)
    _sh("git", "init", "-q", str(upstream))
    (upstream / ".gitignore").write_text("__pycache__/\n")
    (upstream / "backend.py").write_text(BACKEND)
    (upstream / "pyproject.toml").write_text(
        '[build-system]\nrequires = []\nbuild-backend = "backend"\n'
        'backend-path = ["."]\n[project]\nname = "spec-editor"\n'
        'dynamic = ["version"]\n'
    )
    (upstream / "src" / "__init__.py").write_text(
        "from pathlib import Path\n"
        "__version__ = (Path(__file__).parents[1] / 'VERSION').read_text().strip()\n"
    )
    _commit(upstream, "2.0", WORKS)
    clone = tmp_path / "clone"
    _sh("git", "clone", "-q", str(upstream), str(clone))
    env = _venv(tmp_path / "env")
    _sh(env.python, "-m", "pip", "install", "-e", str(clone))
    install = self_update.Install(
        "repository", env.location, python=env.python, root=clone
    )

    def publish(main: str = WORKS) -> self_update.Install:
        _commit(upstream, "2.0.1", main)
        return install

    return publish


@verifies("COM-2853")
def test_repository_install_moves_to_the_tag(repository):
    install = repository()
    result = self_update.apply_update("2.0.1", install=install)
    assert result.status == "updated", result.output
    assert _reported(install) == "2.0.1"
    head = _sh("git", "-C", str(install.root), "describe", "--tags")
    assert head == "v2.0.1"


@verifies("COM-2853")
def test_repository_with_local_changes_is_refused(repository):
    install = repository()
    (install.root / "VERSION").write_text("2.0\n\n")
    result = self_update.apply_update("2.0.1", install=install)
    assert result.status == "refused", result.output
    assert any("merge --ff-only v2.0.1" in c for c in result.commands)
    assert _reported(install) == "2.0"


@verifies("COM-2853")
def test_broken_tag_restores_the_previous_tree(repository):
    install = repository(BROKEN)
    result = self_update.apply_update("2.0.1", install=install)
    assert result.status == "failed", result.output
    assert "spec-editor 2.0 stays installed" in result.message
    assert _reported(install) == "2.0"
    assert _sh("git", "-C", str(install.root), "describe", "--tags") == "v2.0"


@pytest.fixture
def web(tmp_path):
    """The UI server with its update route, and the restarts it asked for."""
    restarts: list[bool] = []
    work: list[str] = []
    update = WebUpdate(
        tmp_path,
        lambda: restarts.append(True),
        running_work=lambda project: list(work),
        poll_s=0.01,
    )
    handler = type("Handler", (commands_ui._UiHandler,), {"update": update})
    (tmp_path / "index.html").write_text("<html><head></head></html>")
    server = ThreadingHTTPServer(
        ("127.0.0.1", 0), partial(handler, directory=str(tmp_path))
    )
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def request(method="GET", path="/api/update", body=None, **headers):
        conn = http.client.HTTPConnection(*server.server_address, timeout=30)
        data = None if body is None else json.dumps(body)
        conn.request(method, path, body=data, headers=headers)
        response = conn.getresponse()
        text = response.read().decode()
        conn.close()
        return response.status, text

    yield update, request, restarts, work
    server.shutdown()
    server.server_close()


def _start(request, update, session=True, **body):
    headers = {SESSION_HEADER: update.session} if session else {}
    asked = {"package": "spec-editor", "version": "2.0.1", **body}
    status, text = request("POST", body=asked, **headers)
    return status, text


@verifies("COM-2853")
def test_web_update_is_refused_without_session_or_for_another_target(web, monkeypatch):
    update, request, restarts, _ = web
    monkeypatch.setattr(self_update, "apply_update", lambda *a, **k: pytest.fail("ran"))
    assert _start(request, update, session=False)[0] == 403
    assert request("POST", body={}, **{SESSION_HEADER: "other"})[0] == 403
    assert _start(request, update, package="requests")[0] == 400
    assert _start(request, update, version="9.9")[0] == 409
    session = {SESSION_HEADER: update.session}
    asked = {"package": "spec-editor", "version": "2.0.1"}
    foreign = {**session, "Origin": "http://evil.example"}
    assert request("POST", body=asked, **foreign)[0] == 403
    rebound = {**session, "Host": "evil.example"}
    assert request("POST", body=asked, **rebound)[0] == 403
    assert update.session in request(path="/")[1]
    assert update.session not in request(path="/", Host="evil.example")[1]
    assert update.thread is None and not restarts


@verifies("COM-2853")
def test_web_update_waits_for_running_work(web, package):
    update, request, restarts, work = web
    install = package()
    work.append("spec-editor run (pid 1)")
    status, text = _start(request, update)
    assert status == 202 and json.loads(text)["running_work"] == work
    update.thread.join(0.2)
    assert update.thread.is_alive() and _reported(install) == "2.0"
    work.clear()
    update.thread.join(120)
    assert restarts == [True] and _reported(install) == "2.0.1"
    assert json.loads(request()[1])["state"] == "restarting"


@verifies("COM-2853")
def test_web_update_now_does_not_wait(web, package):
    update, request, restarts, work = web
    install = package()
    work.append("spec-editor run (pid 1)")
    assert _start(request, update)[0] == 202
    assert _start(request, update, now=True)[0] == 202
    update.thread.join(120)
    assert restarts == [True] and _reported(install) == "2.0.1"


@verifies("COM-2853")
def test_failed_web_update_returns_output_and_keeps_the_old_version(web, package):
    update, request, restarts, _ = web
    install = package(BROKEN)
    assert _start(request, update)[0] == 202
    update.thread.join(120)
    answer = json.loads(request()[1])
    assert answer["state"] == "failed" and "broken release" in answer["output"]
    assert not restarts and _reported(install) == "2.0"


@verifies("COM-2853")
def test_web_status_shows_commands_where_an_update_cannot_work(web, monkeypatch):
    update, request, restarts, _ = web
    monkeypatch.setattr(self_update, "in_container", lambda: True)
    answer = json.loads(request()[1])
    assert answer["newer"] == "2.0.1" and answer["commands"]
    assert _start(request, update)[0] == 409
    assert update.thread is None and not restarts


@verifies("COM-2853")
def test_ui_restarts_itself_after_its_server_is_closed(tmp_path, monkeypatch):
    events: list = []

    class Server:
        def __init__(self, address, handler):
            self.server_address = address
            self.handler = handler.func

        def serve_forever(self):
            self.handler.update._restart()

        def shutdown(self):
            events.append("shutdown")

        def server_close(self):
            events.append("closed")

    (tmp_path / "index.html").write_text("<html><head></head></html>")
    monkeypatch.setattr(commands_ui, "locate_frontend_bundle", lambda: tmp_path)
    monkeypatch.setattr(commands_ui, "ensure_fresh_bundle", lambda bundle: None)
    monkeypatch.setattr(commands_ui, "_find_mcp", lambda project: 41234)
    monkeypatch.setattr(commands_ui, "ThreadingHTTPServer", Server)
    monkeypatch.setattr(commands_ui, "project_servers", lambda project: [])
    monkeypatch.setattr(
        "src.config.project_identity.load_project_identity",
        lambda project: type("Identity", (), {"key": "k"}),
    )
    monkeypatch.setattr(commands_ui.os, "execv", lambda path, argv: events.append(argv))
    result = CliRunner().invoke(
        cli, ["ui", "--no-open", "-p", str(tmp_path), "--port", "3999"]
    )
    assert result.exit_code == 0, result.output
    assert events[:2] == ["shutdown", "closed"]
    command = events[2]
    assert command[0] == sys.executable
    assert command[command.index("--port") + 1] == "3999" and "ui" in command
