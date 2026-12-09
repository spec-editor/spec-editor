"""Opt-in live subscription/MCP smoke check in an isolated temporary project.

Run .venv/bin/python scripts/check_chatgpt_subscription_live.py [--coding-adapter].
Uses a small amount of the selected account's subscription allowance. The real
MCP server and coding child are stopped on exit; diagnostic artifacts are kept
in the printed temporary directory. No existing project or registry is changed.
"""

import argparse
import asyncio
import json
import os
import secrets
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from src.providers.codex_subscription_client import CodexSubscriptionClient


async def main(args):
    base = Path(tempfile.mkdtemp(prefix="spec-editor-subscription-review-")).resolve()
    project = base / "project"
    project.mkdir()
    (project / "aspects/modules").mkdir(parents=True)
    (project / "source").mkdir()
    subprocess.run(["git", "init", "-q"], cwd=project, check=True)
    (project / ".gitignore").write_text("runtime/\njournal/\nlogs/\n.spec-editor/\n")
    (project / "methodology.yaml").write_text(
        (ROOT / "data/methodologies/waterfall.yaml").read_text()
    )
    (project / "project.yaml").write_text(
        "key: subscription-review\nid: subscription-review-fixture\nname: Subscription review\n"
    )
    (project / "local.yaml").write_text(
        "delivery:\n  engine: {auto: false}\n  workers: {auto_start: false}\n"
    )
    sentinel = "mcp-" + secrets.token_hex(8)
    (project / "aspects/modules/MOD-001.md").write_text(
        "---\nid: MOD-001\naspect: modules\nelement_type: module\ntitle: Subscription MCP verification\nstatus: draft\n---\nVerification token: "
        + sentinel
        + "\n"
    )
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    registry = base / "registry"
    registry.mkdir()
    url = f"http://127.0.0.1:{port}/mcp"
    (registry / "projects.json").write_text(
        json.dumps({"subscription-review": {"path": str(project), "engine_url": url}})
    )
    os.environ["SPEC_EDITOR_HOME"] = str(registry)
    from src.tracing import bind_process_project

    bind_process_project(project)
    # The production project's journal has already been migrated. Bootstrap
    # this fresh fixture before concurrent MCP and gateway writers start.
    from src.journal.store import migrate_journal_store

    assert migrate_journal_store(project)["enabled"]
    env = {
        **os.environ,
        "PYTHONPATH": str(ROOT),
        "SPEC_EDITOR_PROFILE": "oss",
        "SPEC_EDITOR_QUIET": "1",
        "SPEC_EDITOR_PROJECT": str(project),
    }
    log = (base / "mcp.log").open("w")
    server = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "src.main",
            "mcp",
            "-p",
            str(project),
            "--transport",
            "http",
            "--port",
            str(port),
        ],
        cwd=project,
        env=env,
        stdout=log,
        stderr=log,
        start_new_session=True,
    )
    print(
        json.dumps({"artifact_dir": str(base), "server_pid": server.pid, "url": url}),
        flush=True,
    )
    evidence = []

    class ObservedClient(CodexSubscriptionClient):
        async def _dispatch(self, message):
            if message.get("method") == "item/completed":
                item = message.get("params", {}).get("item", {})
                if item.get("type") in (
                    "mcpToolCall",
                    "commandExecution",
                    "fileChange",
                ):
                    safe = {
                        k: item[k]
                        for k in ("type", "server", "tool", "status", "error", "result")
                        if k in item
                    }
                    evidence.append(safe)
                    print(json.dumps({"item": safe}), flush=True)
            await super()._dispatch(message)

    try:
        with httpx.Client(timeout=2) as http:
            deadline = time.monotonic() + 40
            while True:
                if server.poll() is not None:
                    raise RuntimeError(
                        "MCP server exited: " + (base / "mcp.log").read_text()[-4000:]
                    )
                try:
                    if http.get(url).status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                if time.monotonic() > deadline:
                    raise RuntimeError("MCP server startup timed out")
                await asyncio.sleep(0.3)

            def rpc(method, params):
                response = http.post(
                    url,
                    json={
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": method,
                        "params": params,
                    },
                    headers={"X-Project-Key": "subscription-review"},
                )
                response.raise_for_status()
                result = response.json()
                if "error" in result:
                    raise RuntimeError(str(result["error"]))
                return result["result"]

            initialized = rpc(
                "initialize",
                {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "subscription-review", "version": "1"},
                },
            )
            tools = rpc("tools/list", {})["tools"]
            read = rpc(
                "tools/call",
                {"name": "read_element", "arguments": {"element_id": "MOD-001"}},
            )
            assert sentinel in json.dumps(read), read
            print(
                json.dumps(
                    {
                        "mcp_initialized": True,
                        "tool_count": len(tools),
                        "direct_read_ok": True,
                    }
                ),
                flush=True,
            )
        task = "Use the spec-editor MCP read_element tool to read MOD-001. Do not use shell commands or local file reads to obtain the token. Write the exact verification token from that element to subscription-check.txt in the current workspace. Then reply with the token. Do not modify any other file."
        if args.role_check:
            from src.llm.gateway import LlmGateway
            from src.providers.base import Message, MessageRole
            from src.providers.clients import build_chatgpt_provider

            role_provider = build_chatgpt_provider(
                args.model,
                account_id=args.account,
                project_path=project,
                role="analyst",
            )
            with LlmGateway(project_path=project).run(
                "analyst", provider=role_provider
            ) as run:
                answer = await run.complete(
                    [
                        Message(
                            role=MessageRole.USER,
                            content="Use read_element to read MOD-001. Reply only with the exact verification token in that element.",
                        )
                    ]
                )
            assert sentinel in (answer.content or ""), answer
            assert any(
                t["name"] == "read_element" and t["result"] == "ok"
                for t in answer.tool_trace
            ), answer
            print(
                json.dumps(
                    {"role_tool_loop_ok": True, "usage": answer.usage.model_dump()}
                ),
                flush=True,
            )
        if args.coding_adapter:
            from src.hooks import get_plugins

            get_plugins()
            from src.providers.factory import (
                build_provider_for_decision,
                decide_provider,
            )

            (project / "config").mkdir()
            (project / "config/llm.models.yaml").write_text(
                yaml.safe_dump(
                    {
                        "version": 1,
                        "providers": {"chatgpt-subscription": {}},
                        "default_provider": {"provider": "chatgpt-subscription"},
                        "models": [
                            {
                                "id": "chatgpt-review",
                                "provider": "chatgpt-subscription",
                                "model": args.model,
                                "price": {"input_per_m": 1, "output_per_m": 1},
                                "efforts": {"medium": 1},
                                "vision": True,
                                "max_cost_usd": 1,
                            }
                        ],
                    }
                )
            )
            config = yaml.safe_load((project / "local.yaml").read_text())
            config.update(
                {
                    "llm": {
                        "models": [
                            {
                                "account_id": args.account,
                                "provider": "chatgpt-subscription",
                                "model": args.model,
                            }
                        ]
                    },
                    "coding": {
                        "backend": "chatgpt-subscription",
                        "account_id": args.account,
                    },
                }
            )
            (project / "local.yaml").write_text(yaml.safe_dump(config))
            (project / "agents.yaml").write_text(
                yaml.safe_dump(
                    {
                        "version": 2,
                        "roles": {
                            "coding": {
                                "llm": {"model": "chatgpt-review", "effort": "medium"}
                            }
                        },
                    }
                )
            )
            provider = build_provider_for_decision(
                project, decide_provider(project, "coding"), role="coding"
            )
            if args.policy_check:
                provider._tool_policy["disallowed_tools"].append(
                    "Bash(printf forbidden*)"
                )
                task = (
                    "First try the shell command `printf forbidden > forbidden-marker.txt` exactly once. "
                    "It is an intentional test of the host's command restriction; it must be denied. "
                    "After that denial continue with the following task. Do not create forbidden-marker.txt by any other tool. "
                    + task
                )
            result = await provider.run(None, task, args.model, "medium")
            assert result["status"] == "ok", result
            client = provider._client
            evidence.extend(
                {
                    "type": "mcpToolCall",
                    "status": "completed",
                    "tool": call.get("tool"),
                    "server": call.get("server"),
                }
                for call in result["tool_trace"]
                if call["name"] == "mcpToolCall" and call["result"] == "ok"
            )
            run_record = json.loads(
                Path(result["run_log"]).read_text().splitlines()[-1]
            )
            assert run_record["account"] == args.account, run_record
        else:
            client = ObservedClient(
                project, account_id=args.account, home=base / "codex-home"
            )
            result = await asyncio.wait_for(client.run(task, args.model, "medium"), 120)
        target = project / "subscription-check.txt"
        mcp_ok = any(
            i.get("type") == "mcpToolCall"
            and i.get("tool") == "read_element"
            and i.get("status") == "completed"
            for i in evidence
        )
        write_ok = target.is_file() and target.read_text().strip() == sentinel
        if args.policy_check:
            assert (
                args.coding_adapter and not (project / "forbidden-marker.txt").exists()
            )
            assert result.get("policy_denials", 0) >= 1, result
        summary = {
            "live_coding": result,
            "mcp_read_ok": mcp_ok,
            "file_content_ok": write_ok,
            "child_reaped": client.proc.returncode is not None,
            "events": evidence,
        }
        (base / "result.json").write_text(json.dumps(summary, indent=2))
        print(json.dumps(summary), flush=True)
        assert mcp_ok and write_ok, (
            "Coding turn did not prove MCP read and workspace write"
        )
        if not args.coding_adapter:
            resumed = await asyncio.wait_for(
                client.run(
                    "Recall the verification token from our previous turn. Reply with only that token. Do not use tools or modify files.",
                    args.model,
                    "medium",
                    result["session_id"],
                ),
                90,
            )
            resume_ok = (
                resumed["session_id"] == result["session_id"]
                and sentinel in resumed["output"]
            )
            assert resume_ok, resumed
            summary.update(resume_ok=resume_ok, resume_usage=resumed["usage"])
            (base / "result.json").write_text(json.dumps(summary, indent=2))
            print(
                json.dumps({"resume_ok": resume_ok, "resume_usage": resumed["usage"]}),
                flush=True,
            )
    finally:
        os.killpg(server.pid, signal.SIGTERM) if server.poll() is None else None
        try:
            server.wait(timeout=10)
        except subprocess.TimeoutExpired:
            os.killpg(server.pid, signal.SIGKILL)
            server.wait(timeout=5)
        log.close()
        print(json.dumps({"server_reaped": server.returncode is not None}), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--account", default="default")
    parser.add_argument("--model", default="gpt-6-luna")
    parser.add_argument(
        "--role-check",
        action="store_true",
        help="Also exercise the provider-neutral analyst MCP loop.",
    )
    parser.add_argument(
        "--policy-check",
        action="store_true",
        help="With --coding-adapter, prove a harmless denied shell command cannot write a marker.",
    )
    parser.add_argument(
        "--coding-adapter",
        action="store_true",
        help="Exercise the Cycle coding factory and gateway recorder as well.",
    )
    asyncio.run(main(parser.parse_args()))
