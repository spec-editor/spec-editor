"""Opt-in live check of the gemini-subscription provider (Antigravity CLI)
in an isolated temporary project.

Run:  .venv/bin/python scripts/check_gemini_subscription_live.py [--roles a,b] [--model M] [--effort E]

Spends a small amount of the signed-in Google account's Antigravity quota
(one short call per role). A real spec-editor MCP server is started for a
throwaway project; every role is called through the LLM gateway exactly as the
pipeline calls it, and the check proves, per role:

- agent roles read the model through MCP (``read_element`` ok in tool_trace)
  and answer with the sentinel token from the element;
- the judge (single-turn, COM-499) gets no MCP and no tools and answers from
  the evidence in its prompt;
- no shell command ran; the run record names provider/model/effort/usage.

Nothing outside the printed temporary directory is changed.
"""

from __future__ import annotations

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

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

DEFAULT_ROLES = (
    "analyst,analysis-coordinator,analysis-validator,delivery-coordinator,"
    "tester,tester-judge,reengineer"
)


def _fixture_project(base: Path, sentinel: str) -> tuple[Path, str, int]:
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
        "key: gemini-review\nid: gemini-review-fixture\nname: Gemini review\n"
    )
    (project / "local.yaml").write_text(
        "delivery:\n  engine: {auto: false}\n  workers: {auto_start: false}\n"
    )
    (project / "aspects/modules/MOD-001.md").write_text(
        "---\nid: MOD-001\naspect: modules\nelement_type: module\n"
        "title: Gemini MCP verification\nstatus: draft\n---\n"
        f"Verification token: {sentinel}\n"
    )
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    registry = base / "registry"
    registry.mkdir()
    url = f"http://127.0.0.1:{port}/mcp"
    (registry / "projects.json").write_text(
        json.dumps({"gemini-review": {"path": str(project), "engine_url": url}})
    )
    os.environ["SPEC_EDITOR_HOME"] = str(registry)
    return project, url, port


async def _wait_for_server(server: subprocess.Popen, url: str, log_path: Path) -> None:
    deadline = time.monotonic() + 60
    async with httpx.AsyncClient(timeout=2) as http:
        while True:
            if server.poll() is not None:
                raise RuntimeError("MCP server exited: " + log_path.read_text()[-4000:])
            try:
                if (await http.get(url)).status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            if time.monotonic() > deadline:
                raise RuntimeError("MCP server startup timed out")
            await asyncio.sleep(0.3)


async def _check_role(project: Path, role: str, sentinel: str, args) -> dict:
    from src.llm.gateway import LlmGateway
    from src.providers.base import Message, MessageRole
    from src.providers.clients import build_gemini_subscription_provider
    from src.providers.mcp_access import is_single_turn_role

    provider = build_gemini_subscription_provider(
        args.model, account_id=args.account, effort=args.effort,
        project_path=project, role=role,
    )
    judge = is_single_turn_role(role)
    if judge:
        prompt = (
            "Evidence pack (already assembled by the host):\n"
            f"- MOD-001 text: 'Verification token: {sentinel}'\n"
            "Reply only with the exact verification token from the evidence."
        )
    else:
        prompt = (
            "Use the spec-editor MCP tool read_element to read MOD-001. Do not use "
            "shell commands or local file reads. Reply only with the exact "
            "verification token written in that element."
        )
    started = time.monotonic()
    with LlmGateway(project_path=project).run(role, provider=provider) as run:
        answer = await run.complete([Message(role=MessageRole.USER, content=prompt)])
    trace = answer.tool_trace or []
    mcp_reads = [
        t for t in trace
        if t.get("name") == "read_element" and t.get("server") == "spec-editor" and t.get("result") == "ok"
    ]
    shell_ok = [t for t in trace if t.get("name") == "run_command" and t.get("result") == "ok"]
    checks = {
        "token_in_answer": sentinel in (answer.content or ""),
        "no_shell": not shell_ok,
        "mcp_read" if not judge else "no_tools": bool(mcp_reads) if not judge else not trace,
    }
    return {
        "role": role,
        "ok": all(checks.values()),
        "checks": checks,
        "tools": [f"{t.get('server') or ''}:{t.get('name')}:{t.get('result')}" for t in trace],
        "usage": answer.usage.model_dump(),
        "effort": provider.effort,
        "seconds": round(time.monotonic() - started, 1),
    }


def _run_records(project: Path) -> int:
    """How many run-log lines in the project name this provider."""
    count = 0
    for path in project.rglob("*.jsonl"):
        try:
            text = path.read_text(errors="replace")
        except OSError:
            continue
        count += text.count('"gemini-subscription"')
    return count


async def main(args) -> int:
    base = Path(tempfile.mkdtemp(prefix="spec-editor-gemini-review-")).resolve()
    sentinel = "gem-" + secrets.token_hex(6)
    project, url, port = _fixture_project(base, sentinel)
    from src.tracing import bind_process_project

    bind_process_project(project)
    from src.journal.store import migrate_journal_store

    assert migrate_journal_store(project)["enabled"]
    env = {
        **os.environ,
        "PYTHONPATH": str(ROOT),
        "SPEC_EDITOR_PROFILE": "oss",
        "SPEC_EDITOR_QUIET": "1",
        "SPEC_EDITOR_PROJECT": str(project),
    }
    log_path = base / "mcp.log"
    log = log_path.open("w")
    server = subprocess.Popen(
        [sys.executable, "-m", "src.main", "mcp", "-p", str(project),
         "--transport", "http", "--port", str(port)],
        cwd=project, env=env, stdout=log, stderr=log, start_new_session=True,
    )
    print(json.dumps({"artifact_dir": str(base), "url": url}), flush=True)
    results: list[dict] = []
    try:
        await _wait_for_server(server, url, log_path)
        for role in [r.strip() for r in args.roles.split(",") if r.strip()]:
            try:
                result = await _check_role(project, role, sentinel, args)
            except Exception as exc:  # noqa: BLE001 - report every role
                result = {"role": role, "ok": False, "error": f"{type(exc).__name__}: {exc}"[:600]}
            results.append(result)
            print(json.dumps(result), flush=True)
        summary = {
            "all_ok": all(r["ok"] for r in results),
            "roles": len(results),
            "run_records_naming_provider": _run_records(project),
        }
        (base / "result.json").write_text(json.dumps({"summary": summary, "roles": results}, indent=2))
        print(json.dumps(summary), flush=True)
        return 0 if summary["all_ok"] else 1
    finally:
        if server.poll() is None:
            os.killpg(server.pid, signal.SIGTERM)
        try:
            server.wait(timeout=10)
        except subprocess.TimeoutExpired:
            os.killpg(server.pid, signal.SIGKILL)
            server.wait(timeout=5)
        log.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--roles", default=DEFAULT_ROLES)
    parser.add_argument("--model", default="gemini-4-neon")
    parser.add_argument("--effort", default="medium")
    parser.add_argument("--account", default="gemini-live-check")
    sys.exit(asyncio.run(main(parser.parse_args())))
