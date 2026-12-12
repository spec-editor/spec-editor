"""Exercise the coding transport with an actual local stdio child process."""

import sys
from types import SimpleNamespace

import pytest

from src.providers.chatgpt_subscription_provider import SubscriptionResponseError
from src.providers.codex_subscription_client import (
    RUNNER_DISPATCH_DIR_ENV,
    CodexSubscriptionClient,
    _workspace_state,
)
from src.tracing import drain_op_events, emit_op_event, verifies


class Tokens:
    def access_token(self):
        return "isolated-oauth-token"


@pytest.mark.parametrize("repository", ["none", "unborn", "committed"])
def test_workspace_snapshots_detect_dirty_edits_and_deletions(tmp_path, repository):
    import subprocess

    if repository != "none":
        subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    path = tmp_path / "source.py"
    path.write_text("initial")
    if repository == "committed":
        subprocess.run(["git", "add", "source.py"], cwd=tmp_path, check=True)
        subprocess.run(
            [
                "git",
                "-c",
                "user.name=Subscription Test",
                "-c",
                "user.email=test@example.test",
                "-c",
                "commit.gpgsign=false",
                "commit",
                "-qm",
                "initial",
            ],
            cwd=tmp_path,
            check=True,
        )
    path.write_text("already dirty")
    before = _workspace_state(tmp_path)
    path.write_text("edited again")
    after = _workspace_state(tmp_path)
    assert before["source.py"] != after["source.py"]
    path.unlink()
    deleted = _workspace_state(tmp_path)
    assert after.get("source.py") != deleted.get("source.py")


@pytest.fixture
def fake_codex(tmp_path, monkeypatch):
    (tmp_path / "project.yaml").write_text("key: subscription-test\nid: fixture\n")
    binary = tmp_path / "codex"
    binary.write_text(
        f"#!{sys.executable}\n"
        + """
import json, os, sys, tomllib
from pathlib import Path
assert os.environ['SPEC_EDITOR_CHATGPT_ACCESS_TOKEN'] == 'isolated-oauth-token'
# @implements COM-2790: subscription coding children carry the test-process mark.
assert os.environ['SPEC_EDITOR_TEST_PROCESS'] == '1'
assert 'OPENAI_API_KEY' not in os.environ
assert 'CLAUDE_CODE_OAUTH_TOKEN' not in os.environ
args = sys.argv[1:]
assert args[:3] == ['app-server', '--listen', 'stdio://']
assert 'features.tool_search=false' in args
mcp = tomllib.loads(next(args[i+1] for i, value in enumerate(args) if value == '-c' and args[i+1].startswith('mcp_servers=')))['mcp_servers']['spec-editor']
assert mcp['enabled_tools'] == ['read_element']
assert mcp['default_tools_approval_mode'] == 'prompt'
assert mcp['tools'] == {'read_element': {'approval_mode': 'approve'}}
assert mcp['http_headers']['X-Project-Key'] == 'subscription-test'
assert mcp['http_headers']['X-Agent-Role'] == 'coding'
def send(value):
    print(json.dumps(value), flush=True)
thread_id = 'thread-test'
trusted = False
for line in sys.stdin:
    message = json.loads(line)
    method = message['method']
    if method == 'initialized':
        continue
    result = {}
    if method == 'initialize':
        assert message['params']['clientInfo']['name'] == 'spec_editor'
    if method == 'hooks/list':
        path = Path(os.environ['CODEX_HOME']) / 'config.toml'
        hook = tomllib.loads(path.read_text())['hooks']['PreToolUse'][0]['hooks'][0]
        result = {'data': [{'hooks': [{'key': 'own-policy', 'currentHash': 'sha256:test',
            'command': hook['command'], 'sourcePath': str(path), 'eventName': 'preToolUse',
            'enabled': True, 'trustStatus': 'trusted' if trusted else 'untrusted'}]}]}
    if method == 'config/batchWrite':
        assert message['params']['edits'][0]['value'] == {'own-policy': {'trusted_hash': 'sha256:test'}}
        trusted = True
    if method in ('thread/start', 'thread/resume'):
        assert message['params']['sandbox'] == 'workspace-write'
        result = {'thread': {'id': thread_id}}
    send({'id': message['id'], 'result': result})
    if method == 'turn/start':
        params = message['params']
        assert params['sandboxPolicy']['networkAccess'] is False
        assert params['approvalPolicy'] == 'never'
        task = params['input'][0]['text']
        if task == 'policy':
            import subprocess
            assert trusted
            response = subprocess.run(hook['command'], shell=True, text=True,
                input=json.dumps({'tool_name': 'Bash', 'tool_input': {'command': 'git push'}}),
                capture_output=True, check=True)
            assert json.loads(response.stdout)['hookSpecificOutput']['permissionDecision'] == 'deny'
        if task == 'stall':
            send({'method': 'thread/tokenUsage/updated', 'params': {'threadId': thread_id,
                'tokenUsage': {'last': {'inputTokens': 10, 'totalTokens': 10}}}})
            continue
        if task == 'hang':
            continue
        if task == 'disconnect':
            break
        if task == 'mcp-failed':
            send({'method': 'item/completed', 'params': {'threadId': thread_id, 'item': {'id': 'read', 'type': 'mcpToolCall', 'server': 'spec-editor', 'tool': 'read_element', 'status': 'failed', 'error': {'message': 'MCP tool call requires approval'}}}})
            send({'method': 'turn/completed', 'params': {'threadId': thread_id, 'turn': {'status': 'completed'}}})
            continue
        if task == 'mcp-recovered':
            for status in ('failed', 'completed'):
                send({'method': 'item/completed', 'params': {'threadId': thread_id, 'item': {'id': status, 'type': 'mcpToolCall', 'server': 'spec-editor', 'tool': 'read_element', 'status': status}}})
        path = Path(params['cwd']) / 'changed.txt'
        path.write_text('implemented')
        if task != 'shell':
            send({'method': 'item/completed', 'params': {'threadId': thread_id, 'item': {'id': 'file', 'type': 'fileChange', 'status': 'completed', 'changes': [{'path': str(path)}]}}})
        send({'method': 'item/agentMessage/delta', 'params': {'threadId': thread_id, 'delta': 'Done'}})
        send({'method': 'thread/tokenUsage/updated', 'params': {'threadId': thread_id, 'tokenUsage': {'last': {'inputTokens': 10, 'outputTokens': 5, 'totalTokens': 15}}}})
        turn = {'status': 'completed'} if task != 'limited' else {'status': 'failed', 'error': {'codexErrorInfo': 'usageLimitExceeded'}}
        send({'method': 'turn/completed', 'params': {'threadId': thread_id, 'turn': turn}})
"""
    )
    binary.chmod(0o700)
    monkeypatch.setenv("OPENAI_API_KEY", "must-not-leak")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "must-not-leak")
    monkeypatch.setattr(
        "src.providers.codex_subscription_client.build_mcp_access",
        lambda *a, **kw: SimpleNamespace(
            available=True,
            config={
                "mcpServers": {"spec-editor": {"url": "http://127.0.0.1:9999/mcp"}}
            },
            allowed_tools=("read_element",),
        ),
    )
    return binary


@pytest.mark.asyncio
async def test_stdio_coding_edits_workspace_and_resumes(tmp_path, fake_codex):
    for session in ("", "thread-test"):
        client = CodexSubscriptionClient(
            tmp_path,
            account_id="default",
            binary=str(fake_codex),
            token_source=Tokens(),
            home=tmp_path / "isolated-home",
        )
        result = await client.run("implement", "model", "medium", session)
        assert result["files_changed"] == ["changed.txt"]
        assert result["output"] == "Done" and result["session_id"] == "thread-test"
        assert (tmp_path / "changed.txt").read_text() == "implemented"
        assert result["usage"]["totalTokens"] == 15
        assert client.proc.returncode is not None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "task,code",
    [
        ("limited", "usageLimitExceeded"),
        ("disconnect", "app_server_disconnected"),
        ("mcp-failed", "spec_editor_mcp_failed"),
    ],
)
async def test_failed_coding_never_succeeds(tmp_path, fake_codex, task, code):
    client = CodexSubscriptionClient(
        tmp_path,
        account_id="default",
        binary=str(fake_codex),
        token_source=Tokens(),
        home=tmp_path / "isolated-home",
    )
    with pytest.raises(SubscriptionResponseError) as error:
        await client.run(task, "model")
    assert error.value.code == code
    assert client.proc.returncode is not None


@pytest.mark.asyncio
async def test_cancellation_reaps_child(tmp_path, fake_codex):
    import asyncio

    client = CodexSubscriptionClient(
        tmp_path,
        account_id="default",
        binary=str(fake_codex),
        token_source=Tokens(),
        home=tmp_path / "isolated-home",
    )
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(client.run("hang", "model"), 0.5)
    assert client.proc.returncode is not None


@pytest.mark.asyncio
async def test_shell_edits_without_file_change_events_are_reported(
    tmp_path, fake_codex
):
    client = CodexSubscriptionClient(
        tmp_path,
        account_id="default",
        binary=str(fake_codex),
        token_source=Tokens(),
        home=tmp_path / "isolated-home",
    )
    result = await client.run("shell", "model")
    assert result["files_changed"] == ["changed.txt"]


@pytest.mark.asyncio
async def test_mcp_failure_can_recover_and_records_tool_identity(tmp_path, fake_codex):
    client = CodexSubscriptionClient(
        tmp_path,
        account_id="default",
        binary=str(fake_codex),
        token_source=Tokens(),
        home=tmp_path / "isolated-home",
    )
    result = await client.run("mcp-recovered", "model")
    calls = [call for call in result["tool_trace"] if call["name"] == "mcpToolCall"]
    assert [call["result"] for call in calls] == ["error", "ok"]
    assert all(
        call["server"] == "spec-editor" and call["tool"] == "read_element"
        for call in calls
    )
    assert result["files_changed"] == ["changed.txt"]


@pytest.mark.asyncio
async def test_owned_hook_is_trusted_before_coding_and_policy_is_cleaned(
    tmp_path, fake_codex
):
    client = CodexSubscriptionClient(
        tmp_path,
        account_id="default",
        binary=str(fake_codex),
        token_source=Tokens(),
        home=tmp_path / "isolated-home",
        tool_policy={
            "allowed_tools": ["Bash", "Write"],
            "disallowed_tools": ["Bash(git push*)"],
        },
    )
    result = await client.run("policy", "model")
    assert result["policy_checks"] == result["policy_denials"] == 1
    assert not list(client.home.glob("coder-policy-*"))
    assert client.proc.returncode is not None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "task,reason", [("implement", "turn_limit"), ("stall", "stall")]
)
async def test_coding_limits_stop_and_reap_child(tmp_path, fake_codex, task, reason):
    from src.providers.coding_limits import CodingRunLimits, CodingRunStoppedError

    _BIG = dict(
        max_turns=150,
        stall_turns=15,
        stall_turns_before_first_edit=60,
        repeat_limit=4,
        cost_budget_usd=8.0,
        refusals_limit=3,
    )

    limits = (
        CodingRunLimits(**{**_BIG, "max_turns": 1})
        if task == "implement"
        else CodingRunLimits(**{**_BIG, "stall_turns_before_first_edit": 1})
    )
    client = CodexSubscriptionClient(
        tmp_path,
        account_id="default",
        binary=str(fake_codex),
        token_source=Tokens(),
        home=tmp_path / "isolated-home",
        limits=limits,
    )
    with pytest.raises(CodingRunStoppedError) as error:
        await client.run(task, "model")
    assert error.value.reason == reason
    assert client.files_changed == (["changed.txt"] if task == "implement" else [])
    assert client.proc.returncode is not None


@pytest.mark.asyncio
async def test_mcp_carries_the_gateway_run_identity(tmp_path, fake_codex):
    from src.journal.context import run_context

    class CaptureClient(CodexSubscriptionClient):
        def command(self, mcp):
            assert mcp["spec-editor"]["http_headers"]["X-Run-Id"] == "gateway-run"
            return super().command(mcp)

    client = CaptureClient(
        tmp_path,
        account_id="default",
        binary=str(fake_codex),
        token_source=Tokens(),
        home=tmp_path / "isolated-home",
    )
    with run_context(run_id="gateway-run"):
        result = await client.run("implement", "model")
    assert result["files_changed"] == ["changed.txt"]


@pytest.mark.asyncio
async def test_usage_sums_model_calls_only_for_current_turn_and_deduplicates(tmp_path):
    client = CodexSubscriptionClient(
        tmp_path, account_id="default", token_source=Tokens(), home=tmp_path
    )
    client._turn_active = True
    client._turn_id = "current"

    async def update(turn, last, total):
        await client._dispatch(
            {
                "method": "thread/tokenUsage/updated",
                "params": {
                    "threadId": "thread",
                    "turnId": turn,
                    "tokenUsage": {
                        "last": {"totalTokens": last},
                        "total": {"totalTokens": total},
                    },
                },
            }
        )

    await update("old", 100, 100)
    await update("current", 10, 110)
    await update("current", 20, 130)
    await update("current", 20, 130)
    assert client._usage["totalTokens"] == 30


@pytest.mark.asyncio
@verifies("COM-2880.isolate_coding_op_events")
async def test_coding_run_never_writes_op_events_into_edited_workspace(
    tmp_path, fake_codex
):
    """Op events emitted during a coding turn never create runtime/op_events.db in workspace."""

    def on_spawn(_proc):
        emit_op_event(
            "codex/turn_probe",
            "error",
            "coding turn probe",
            element_id="COM-2880",
            operation="isolate_coding_op_events",
            trace_level="info",
        )

    client = CodexSubscriptionClient(
        tmp_path,
        account_id="default",
        binary=str(fake_codex),
        token_source=Tokens(),
        home=tmp_path / "isolated-home",
        on_spawn=on_spawn,
    )
    result = await client.run("implement", "model")
    drain_op_events(timeout=5)
    assert result["files_changed"] == ["changed.txt"]
    for suffix in ("", "-wal", "-shm"):
        assert not (tmp_path / "runtime" / f"op_events.db{suffix}").exists()


@pytest.mark.asyncio
@verifies("REQ-512")
async def test_sandboxed_turn_dispatches_long_run_outside_sandbox_without_ci_tokens(
    tmp_path, monkeypatch
):
    """CodexSubscriptionClient._run_once_isolated runs an out-of-sandbox runner
    dispatcher via SPEC_EDITOR_RUNNER_DISPATCH_DIR in writableRoots, strips CI
    tokens from the coder environment, and tears down the dispatch directory."""
    import json
    from pathlib import Path

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (tmp_path / "project.yaml").write_text("key: subscription-test\nid: fixture\n")

    for secret_key in (
        "GITLAB_TOKEN",
        "GITLAB_PRIVATE_TOKEN",
        "CI_JOB_TOKEN",
        "GITHUB_TOKEN",
        "GH_TOKEN",
        "GH_ENTERPRISE_TOKEN",
        "CUSTOM_CI_TOKEN",
    ):
        monkeypatch.setenv(secret_key, "ci-secret-must-not-enter-coder-env")
    monkeypatch.setenv("HOST_KEYCHAIN_FIXTURE", "host-only-gitlab-secret")
    monkeypatch.setattr(
        "src.providers.codex_subscription_client.build_mcp_access",
        lambda *a, **kw: SimpleNamespace(
            available=True,
            config={
                "mcpServers": {"spec-editor": {"url": "http://127.0.0.1:9999/mcp"}}
            },
            allowed_tools=("read_element",),
        ),
    )

    sandbox_client_script = tmp_path / "sandbox_bridge_client.py"
    sandbox_client_script.write_text(
        f"#!{sys.executable}\n"
        + """
import json, os, sys, time, uuid
from pathlib import Path

for forbidden in (
    "GITLAB_TOKEN",
    "GITLAB_PRIVATE_TOKEN",
    "CI_JOB_TOKEN",
    "GITHUB_TOKEN",
    "GH_TOKEN",
    "GH_ENTERPRISE_TOKEN",
    "CUSTOM_CI_TOKEN",
    "HOST_KEYCHAIN_FIXTURE",
):
    assert forbidden not in os.environ, forbidden

dispatch_dir = Path(os.environ["SPEC_EDITOR_RUNNER_DISPATCH_DIR"])
req_id = uuid.uuid4().hex
req_path = dispatch_dir / f"{req_id}.req.json"
tmp_req = dispatch_dir / f".{req_id}.tmp"
res_path = dispatch_dir / f"{req_id}.res.json"
tmp_req.write_text(json.dumps({"id": req_id, "command": sys.argv[1]}), encoding="utf-8")
os.replace(tmp_req, req_path)
deadline = time.monotonic() + 5.0
while not res_path.is_file():
    assert time.monotonic() < deadline, "timed out waiting for out-of-sandbox dispatcher"
    time.sleep(0.02)
payload = json.loads(res_path.read_text(encoding="utf-8"))
res_path.unlink(missing_ok=True)
assert "host-only-gitlab-secret" not in json.dumps(payload)
print(payload["output"])
raise SystemExit(payload["exit_code"])
"""
    )

    router_script = tmp_path / "router.py"
    router_script.write_text(
        f"#!{sys.executable}\n"
        + f"""
import argparse, json, os, shlex, sys
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("--dispatch-request")
parser.add_argument("--dispatch-response")
args = parser.parse_args()
if args.dispatch_request:
    assert "SPEC_EDITOR_RUNNER_DISPATCH_DIR" not in os.environ
    assert "SPEC_EDITOR_CODER_SANDBOX" not in os.environ
    assert "CODEX_SANDBOX" not in os.environ
    assert os.environ.get("HOST_KEYCHAIN_FIXTURE") == "host-only-gitlab-secret"
    req = json.loads(Path(args.dispatch_request).read_text(encoding="utf-8"))
    out = {{"status": "ok", "decision": "runner", "exit_code": 0, "output": f"runner:{{req['command']}}"}}
    res_path = Path(args.dispatch_response)
    tmp_res = res_path.with_suffix(".tmp")
    tmp_res.write_text(json.dumps(out), encoding="utf-8")
    os.replace(tmp_res, res_path)
    raise SystemExit(0)

event = json.load(sys.stdin)
cmd = (event.get("tool_input") or {{}}).get("command", "")
rewritten = shlex.join([{sys.executable!r}, {str(sandbox_client_script)!r}, cmd])
print(json.dumps({{
    "hookSpecificOutput": {{
        "hookEventName": "PreToolUse",
        "permissionDecision": "allow",
        "updatedInput": {{"command": rewritten}},
    }}
}}))
"""
    )

    record_file = tmp_path / "recorded_dispatch.json"
    codex_bin = tmp_path / "codex_dispatch"
    codex_bin.write_text(
        f"#!{sys.executable}\n"
        + f"""
import json, os, subprocess, sys, tomllib
from pathlib import Path

for forbidden in (
    "GITLAB_TOKEN",
    "GITLAB_PRIVATE_TOKEN",
    "CI_JOB_TOKEN",
    "GITHUB_TOKEN",
    "GH_TOKEN",
    "GH_ENTERPRISE_TOKEN",
    "CUSTOM_CI_TOKEN",
    "HOST_KEYCHAIN_FIXTURE",
):
    assert forbidden not in os.environ, forbidden

dispatch_dir = os.environ["SPEC_EDITOR_RUNNER_DISPATCH_DIR"]
assert Path(dispatch_dir).is_dir()
assert str(Path(dispatch_dir).resolve()) == dispatch_dir

def send(val):
    print(json.dumps(val), flush=True)

hook_cmd = ""
trusted = False
for line in sys.stdin:
    msg = json.loads(line)
    method = msg["method"]
    if method == "initialized":
        continue
    res = {{}}
    if method == "hooks/list":
        cfg = Path(os.environ["CODEX_HOME"]) / "config.toml"
        hook = tomllib.loads(cfg.read_text())["hooks"]["PreToolUse"][0]["hooks"][0]
        hook_cmd = hook["command"]
        res = {{"data": [{{"hooks": [{{"key": "own-policy", "currentHash": "sha256:test",
            "command": hook_cmd, "sourcePath": str(cfg), "eventName": "preToolUse",
            "enabled": True, "trustStatus": "trusted" if trusted else "untrusted"}}]}}]}}
    elif method == "config/batchWrite":
        trusted = True
    elif method in ("thread/start", "thread/resume"):
        res = {{"thread": {{"id": "thread-dispatch"}}}}
    send({{"id": msg["id"], "result": res}})
    if method == "turn/start":
        params = msg["params"]
        roots = params["sandboxPolicy"]["writableRoots"]
        assert dispatch_dir in roots
        assert params["cwd"] in roots
        assert params["sandboxPolicy"]["networkAccess"] is False
        Path({str(record_file)!r}).write_text(
            json.dumps({{"dispatch_dir": dispatch_dir, "writable_roots": roots}}),
            encoding="utf-8",
        )
        hook_proc = subprocess.run(
            hook_cmd,
            shell=True,
            text=True,
            input=json.dumps({{"tool_name": "Bash", "tool_input": {{"command": "pytest -q tests"}}}}),
            capture_output=True,
            check=True,
        )
        rewritten_cmd = json.loads(hook_proc.stdout)["hookSpecificOutput"]["updatedInput"]["command"]
        ran = subprocess.run(rewritten_cmd, shell=True, text=True, capture_output=True, check=True)
        send({{"method": "item/agentMessage/delta", "params": {{"threadId": "thread-dispatch", "delta": ran.stdout.strip()}}}})
        send({{"method": "turn/completed", "params": {{"threadId": "thread-dispatch", "turn": {{"status": "completed"}}}}}})
"""
    )
    codex_bin.chmod(0o700)

    client = CodexSubscriptionClient(
        tmp_path,
        account_id="default",
        binary=str(codex_bin),
        token_source=Tokens(),
        home=tmp_path / "isolated-home",
        workspace_path=workspace,
        tool_policy={
            "allowed_tools": ["Bash", "Write"],
            "disallowed_tools": [],
            "shell_router": [sys.executable, str(router_script)],
        },
    )
    result = await client.run("run-suite", "model")
    assert result["output"] == "runner:pytest -q tests"
    assert result["files_changed"] == []
    recorded = json.loads(record_file.read_text(encoding="utf-8"))
    assert recorded["dispatch_dir"] in recorded["writable_roots"]
    assert not Path(recorded["dispatch_dir"]).exists()


@pytest.mark.asyncio
@verifies("REQ-512")
async def test_runner_dispatcher_tears_down_on_cancellation(tmp_path, monkeypatch):
    """Cancelling a turn stops any in-flight host dispatch child and deletes the dispatch dir."""
    import asyncio
    import json
    import os
    from pathlib import Path

    (tmp_path / "project.yaml").write_text("key: subscription-test\nid: fixture\n")
    monkeypatch.setattr(
        "src.providers.codex_subscription_client.build_mcp_access",
        lambda *a, **kw: SimpleNamespace(
            available=True,
            config={
                "mcpServers": {"spec-editor": {"url": "http://127.0.0.1:9999/mcp"}}
            },
            allowed_tools=("read_element",),
        ),
    )

    state_file = tmp_path / "inflight.json"
    slow_dispatcher = tmp_path / "slow_dispatcher.py"
    slow_dispatcher.write_text(
        f"#!{sys.executable}\n"
        + f"""
import json, os, time
from pathlib import Path

Path({str(state_file)!r}).write_text(
    json.dumps({{"pid": os.getpid()}}),
    encoding="utf-8",
)
time.sleep(30)
"""
    )

    dispatch_dir_record = tmp_path / "dispatch_dir.txt"
    codex_bin = tmp_path / "codex_cancel"
    codex_bin.write_text(
        f"#!{sys.executable}\n"
        + f"""
import json, os, sys, tomllib
from pathlib import Path

dispatch_dir = Path(os.environ[{RUNNER_DISPATCH_DIR_ENV!r}])
Path({str(dispatch_dir_record)!r}).write_text(str(dispatch_dir), encoding="utf-8")

def send(val):
    print(json.dumps(val), flush=True)

trusted = False
for line in sys.stdin:
    msg = json.loads(line)
    method = msg["method"]
    if method == "initialized":
        continue
    res = {{}}
    if method == "hooks/list":
        cfg = Path(os.environ["CODEX_HOME"]) / "config.toml"
        hook = tomllib.loads(cfg.read_text())["hooks"]["PreToolUse"][0]["hooks"][0]
        res = {{"data": [{{"hooks": [{{"key": "own-policy", "currentHash": "sha256:test",
            "command": hook["command"], "sourcePath": str(cfg), "eventName": "preToolUse",
            "enabled": True, "trustStatus": "trusted" if trusted else "untrusted"}}]}}]}}
    elif method == "config/batchWrite":
        trusted = True
    elif method in ("thread/start", "thread/resume"):
        res = {{"thread": {{"id": "t"}}}}
    send({{"id": msg["id"], "result": res}})
    if method == "turn/start":
        (dispatch_dir / "hang.req.json").write_text(json.dumps({{"id": "hang"}}), encoding="utf-8")
"""
    )
    codex_bin.chmod(0o700)

    client = CodexSubscriptionClient(
        tmp_path,
        account_id="default",
        binary=str(codex_bin),
        token_source=Tokens(),
        home=tmp_path / "isolated-home",
        tool_policy={
            "allowed_tools": ["Bash"],
            "disallowed_tools": [],
            "runner_dispatcher": [sys.executable, str(slow_dispatcher)],
        },
    )

    async def wait_until_spawned_then_hang():
        await client.run("hang", "model")

    task = asyncio.create_task(wait_until_spawned_then_hang())
    for _ in range(100):
        if state_file.is_file():
            break
        await asyncio.sleep(0.02)
    assert state_file.is_file()
    dispatcher_pid = json.loads(state_file.read_text(encoding="utf-8"))["pid"]
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    dispatch_dir = Path(dispatch_dir_record.read_text(encoding="utf-8"))
    assert not dispatch_dir.exists()
    with pytest.raises(ProcessLookupError):
        os.kill(dispatcher_pid, 0)
