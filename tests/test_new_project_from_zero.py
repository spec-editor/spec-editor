"""Fresh-install acceptance through real CLI processes."""

import json
import os
import signal
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest
import yaml

from src.tracing import implements_module, verifies
from tests.installation_isolation import allocate_worker_port, stop_process

implements_module("COM-1384", "COM-1340", "COM-602")


ROOT = Path(__file__).resolve().parents[1]
_PKG = "spec_editor" if os.environ.get("SPEC_EDITOR_ACCEPTANCE_INSTALLED") else "src"


@pytest.fixture
def installation(tmp_path):
    project = tmp_path / "new-project"
    outside = tmp_path / "outside"
    outside.mkdir()
    env = {
        **os.environ,
        "PYTHONPATH": ""
        if os.environ.get("SPEC_EDITOR_ACCEPTANCE_INSTALLED")
        else str(ROOT),
        "SPEC_EDITOR_HOME": str(tmp_path / "installation"),
        "SPEC_EDITOR_LOOP_STATE_DIR": str(tmp_path / "loops"),
        "SPEC_EDITOR_PROJECT": "",
        "SPEC_EDITOR_NATIVE_CORE": "",
        "SPEC_EDITOR_PROFILE": "oss",
        "SPEC_EDITOR_QUIET": "1",
    }
    # The default port may be held by another server on a shared host (REQ-223).
    with _socket() as reserve:
        env["SPEC_EDITOR_CONTROL_PORT"] = str(reserve.getsockname()[1])
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            f"{_PKG}.main",
            "init",
            "-p",
            str(project),
            "--non-interactive",
        ],
        cwd=outside,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return project, outside, env


@verifies("COM-1384", "COM-2256")
def test_new_project_from_zero_stdio_restart_and_registry(installation):
    """Check restart and registry routes against init's declared permissions."""
    project, outside, env = installation
    models = yaml.safe_load((project / "config/llm.models.yaml").read_text())
    allowed_roles = {
        role for model in models["models"] for role in model["allowed_roles"]
    }
    requests = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {
                "name": "registry_get",
                "arguments": {"project_path": str(project)},
            },
        },
        {"jsonrpc": "2.0", "id": 3, "method": "shutdown"},
    ]
    for _ in range(2):
        result = subprocess.run(
            [sys.executable, "-m", f"{_PKG}.main", "mcp", "-p", str(project)],
            input="".join(json.dumps(request) + "\n" for request in requests),
            cwd=outside,
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        replies = [
            json.loads(line)
            for line in result.stdout.splitlines()
            if line.startswith('{"jsonrpc"')
        ]
        registry = next(reply["result"] for reply in replies if reply["id"] == 2)
        assert not registry.get("isError"), registry
        data = json.loads(registry["content"][0]["text"])
        assert data["agents"], data
        assert any(agent["role"] in allowed_roles for agent in data["agents"]), data
        for agent in data["agents"]:
            if agent["role"] in allowed_roles:
                assert agent["resolved_llm"], agent
                assert not agent["resolved_llm_unknown_reason"], agent
            else:
                # Methodology-only roles are visible but have no pipeline permission.
                assert agent["resolved_llm"] is None, agent
                assert "allows only for:" in (
                    agent["resolved_llm_unknown_reason"] or ""
                ), agent
        assert "JournalContinuityError" not in result.stderr
    result = subprocess.run(
        [sys.executable, "-m", f"{_PKG}.main", "validate", "-p", str(project)],
        cwd=outside,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def _socket():
    sock = socket.socket()
    # Match _claim_port (installation_isolation.py): a prior step's TIME_WAIT
    # on Linux is not an active listener; occupied.listen() still blocks binds.
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind(("127.0.0.1", allocate_worker_port()))
    except PermissionError:
        sock.close()
        if os.environ.get("CI"):
            raise
        pytest.skip("This sandbox forbids binding localhost sockets")
    return sock


def _get(url):
    with urllib.request.urlopen(url, timeout=1) as response:
        return response.read()


def test_new_project_from_zero_ui_command_free_port(installation, tmp_path):
    project, outside, env = installation
    bundle = os.environ.get("SPEC_EDITOR_FRONTEND_DIR")
    if not bundle:
        # Transport fixture for Python-only jobs; CI's frontend job uses its actual export.
        fixture = tmp_path / "frontend"
        fixture.mkdir()
        (fixture / "index.html").write_text(
            "<html><head></head><body>UI fixture</body></html>"
        )
        bundle = str(fixture)
    env["SPEC_EDITOR_FRONTEND_DIR"] = bundle
    # An explicit SPEC_EDITOR_CONTROL_PORT is used as configured (SRC-BUG-744 F3);
    # the probed candidate is a stale runtime record naming a busy foreign port.
    env.pop("SPEC_EDITOR_CONTROL_PORT", None)
    with _socket() as occupied:
        occupied.listen()
        for _ in range(2):
            runtime = project / "runtime"
            runtime.mkdir(exist_ok=True)
            (runtime / "mcp-http.json").write_text(
                json.dumps({"port": occupied.getsockname()[1]})
            )
            with _socket() as reserve:
                ui_port = reserve.getsockname()[1]
            with (tmp_path / "ui.log").open("w+") as output:
                proc = subprocess.Popen(
                    [
                        sys.executable,
                        "-m",
                        f"{_PKG}.main",
                        "ui",
                        "--no-open",
                        "-p",
                        str(project),
                        "--port",
                        str(ui_port),
                    ],
                    cwd=outside,
                    env=env,
                    stdout=output,
                    stderr=output,
                    text=True,
                )
                try:
                    deadline = time.monotonic() + 60
                    while True:
                        assert proc.poll() is None, (tmp_path / "ui.log").read_text()
                        try:
                            page = _get(f"http://127.0.0.1:{ui_port}/")
                            break
                        except OSError:
                            assert time.monotonic() < deadline, (
                                tmp_path / "ui.log"
                            ).read_text()
                            time.sleep(0.1)
                    assert str(project).encode() in page
                    capabilities = json.loads(
                        _get(f"http://127.0.0.1:{ui_port}/capabilities")
                    )
                    assert capabilities["project"]["path"] == str(project)
                    record = json.loads(
                        (project / "runtime" / "mcp-http.json").read_text()
                    )
                    assert record["port"] != occupied.getsockname()[1]
                    request = urllib.request.Request(
                        f"http://127.0.0.1:{ui_port}/api/mcp",
                        data=json.dumps(
                            {
                                "jsonrpc": "2.0",
                                "id": 1,
                                "method": "tools/call",
                                "params": {
                                    "name": "list_all_elements",
                                    "arguments": {"project_path": str(project)},
                                },
                            }
                        ).encode(),
                        headers={"Content-Type": "application/json"},
                    )
                    with urllib.request.urlopen(request, timeout=10) as response:
                        assert not json.load(response)["result"].get("isError")
                    proc.send_signal(signal.SIGINT)
                    assert proc.wait(timeout=15) == 0
                    assert (
                        f"http://127.0.0.1:{ui_port}"
                        in (tmp_path / "ui.log").read_text()
                    )
                    with pytest.raises(OSError):
                        _get(f"http://127.0.0.1:{record['port']}/mcp")
                finally:
                    stop_process(proc, timeout=10.0)


@verifies("COM-152")
def test_new_project_from_zero_runs_an_agent_task(installation, tmp_path):
    project, outside, env = installation
    binary = tmp_path / "bin"
    binary.mkdir()
    # Only the external subscription CLI is simulated; registry resolution,
    # provider construction, subprocess launch and the agent loop are real.
    executable = binary / "claude"
    executable.write_text(
        f"#!{sys.executable}\n"
        "import json, sys\n"
        "if '--version' in sys.argv: print('test-claude 1.0')\n"
        "elif '--help' in sys.argv: print('--effort')\n"
        "else:\n"
        " sys.stdin.read()\n"
        " print(json.dumps({'type': 'result', 'result': 'task completed', 'usage': {'input_tokens': 10, 'output_tokens': 2}, 'total_cost_usd': 0.0, 'is_error': False}))\n"
    )
    executable.chmod(0o755)
    env["PATH"] = str(binary) + os.pathsep + env.get("PATH", "")
    # A role run needs the project's own server (COM-152): no stdio fallback.
    port = int(env["SPEC_EDITOR_CONTROL_PORT"])
    script = """
import asyncio, sys
from pathlib import Path
from src.agents.registry import AgentRegistry
from src.agents.factory import AgentFactory
from src.agents.role import AgentRole
from src.config.methodology import load_methodology
from src.config.project_identity import ensure_project_identity
from src.config.project_registry import registry_home
from src.journal.context import run_context
from src.providers import create_provider_for_role
from src.storage.filesystem import shared_storage
from src.tracing import bind_from_args_or_env
project = Path(sys.argv[1])
bind_from_args_or_env(project)
# COM-1369 requires registration before a role run. Explicitly use this
# test installation: temporary copies skip implicit registration (REQ-159).
ensure_project_identity(project, home_dir=registry_home())
registry = AgentRegistry.load(project)
role = next(iter(registry.config.agents.values())).role
resolved = registry.resolve_role_llm(role)
assert resolved.provider == 'claude-code' and resolved.provider_model == 'sonnet', resolved
provider = create_provider_for_role(project, role, registry=registry)
agent = AgentFactory(provider, shared_storage(project), load_methodology(project / 'methodology.yaml')).create(AgentRole(name=role, writable=False, prompt='Complete the task.'))
with run_context(project_path=str(project), agent=role, run_id='fresh-agent-task'):
    result = asyncio.run(agent.run('Complete the test task.'))
assert result.content == 'task completed', result
print('agent-task-ok')
""".replace("from src.", f"from {_PKG}.")
    server_args = ["-p", str(project), "--transport", "http", "--port", str(port)]
    with (tmp_path / "mcp.log").open("w+") as output:
        server = subprocess.Popen(
            [sys.executable, "-m", f"{_PKG}.main", "mcp", *server_args],
            cwd=outside,
            env=env,
            stdout=output,
            stderr=output,
            text=True,
        )
        try:
            deadline = time.monotonic() + 60
            while True:
                assert server.poll() is None, (tmp_path / "mcp.log").read_text()
                try:
                    _get(f"http://127.0.0.1:{port}/capabilities")
                    break
                except OSError:
                    assert time.monotonic() < deadline, (
                        tmp_path / "mcp.log"
                    ).read_text()
                    time.sleep(0.1)
            for _ in range(2):
                result = subprocess.run(
                    [sys.executable, "-c", script, str(project)],
                    cwd=outside,
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
                assert result.returncode == 0, result.stdout + result.stderr
                assert "agent-task-ok" in result.stdout
        finally:
            stop_process(server, timeout=15.0)
