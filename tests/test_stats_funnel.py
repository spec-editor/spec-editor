"""Tests for anonymized unhandled error signature capture (COM-3078)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from click.testing import CliRunner

from src.journal import KNOWN_KINDS, JournalReader, reset_journal_cache
from src.journal.error_signature import (
    ERROR_SIGNATURE_KIND,
    build_error_signature,
    capture_error_signature,
    wrap_excepthook,
)
from src.journal.funnel import funnel_summary
from src.tracing import verifies


def _make_product_raiser(module_name: str, exc_cls: type[Exception], message: str):
    """Build a function whose ``__globals__['__name__']`` is ``module_name``."""
    ns: dict[str, object] = {
        "__name__": module_name,
        "exc_cls": exc_cls,
        "msg": message,
    }
    exec(
        compile(
            "def _boom(*_args, **_kwargs):\n    raise exc_cls(msg)\n",
            f"<{module_name}>",
            "exec",
        ),
        ns,
    )
    return ns["_boom"]


def _raise_from_product_module(
    module_name: str,
    exc_cls: type[Exception],
    message: str,
    *,
    via_stdlib: bool = False,
) -> BaseException:
    """Create and catch an exception whose innermost product frame is ``module_name``."""
    ns: dict[str, object] = {
        "__name__": module_name,
        "json": json,
        "exc_cls": exc_cls,
        "msg": message,
    }
    if via_stdlib:
        code = "def _boom():\n    return json.loads('{not-json: ' + msg)\n"
    else:
        code = "def _boom():\n    raise exc_cls(msg)\n"
    exec(compile(code, f"<{module_name}>", "exec"), ns)
    try:
        ns["_boom"]()  # type: ignore[operator]
    except Exception as exc:
        return exc
    raise AssertionError("expected exception")


@verifies("COM-3078")
def test_unhandled_error_signature_capture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reset_journal_cache()
    assert ERROR_SIGNATURE_KIND in KNOWN_KINDS

    # 1. Pure external traceback (no product frame) is ignored and never leaks external module names.
    try:
        raise ValueError("EXTERNAL_ONLY_SECRET /Users/alice/secret.txt")
    except ValueError as ext_exc:
        assert build_error_signature(ext_exc) is None
        assert capture_error_signature(tmp_path / "unused", ext_exc) is None

    # 2. Product frame calling stdlib: innermost product module/line is kept; stdlib and test frames stripped.
    stdlib_exc = _raise_from_product_module(
        "src.sample_parser",
        ValueError,
        "STDLIB_SECRET_TEXT /private/secret/path",
        via_stdlib=True,
    )
    stdlib_sig = build_error_signature(stdlib_exc)
    assert stdlib_sig is not None
    assert set(stdlib_sig.keys()) == {"exception_type", "module", "line", "version"}
    assert stdlib_sig["exception_type"] == "JSONDecodeError"
    assert stdlib_sig["module"] == "src.sample_parser"
    assert stdlib_sig["line"] == 2
    assert isinstance(stdlib_sig["version"], str) and stdlib_sig["version"]
    serialized_stdlib = json.dumps(stdlib_sig)
    assert "STDLIB_SECRET_TEXT" not in serialized_stdlib
    assert "/private/secret/path" not in serialized_stdlib
    assert "json" not in serialized_stdlib
    assert "tests" not in serialized_stdlib

    # 3. Init project and verify COM-1282 (init still omits error reporting and report_errors).
    from src.cli.commands_init import init as init_cmd

    project = tmp_path / "proj"
    asked: list[str] = []

    def _confirm(prompt, default=False, **_kwargs):
        asked.append(str(prompt))
        return default

    monkeypatch.setattr("click.confirm", _confirm)
    init_res = CliRunner().invoke(
        init_cmd, ["-p", str(project), "-m", "lean", "--non-interactive"]
    )
    assert init_res.exit_code == 0, init_res.output
    for text in [init_res.output, *asked]:
        low = text.lower()
        assert "error report" not in low and "report_errors" not in low, text
        assert "stack trace" not in low and "stack-trace" not in low, text
    local_settings = yaml.safe_load((project / "local.yaml").read_text()) or {}
    assert "report_errors" not in local_settings

    # 4. CLI unhandled error path (src.main.cli)
    import src.cli.commands_stats as commands_stats
    import src.main as main_mod

    cli_secret = "CLI_SECRET_TOKEN_999 /Users/alice/private.md"
    cli_boom_fn = _make_product_raiser(
        "src.cli.commands_stats", RuntimeError, cli_secret
    )
    monkeypatch.setattr(commands_stats, "funnel_summary", cli_boom_fn)

    cli_res = CliRunner().invoke(main_mod.cli, ["stats", "funnel", "-p", str(project)])
    assert cli_res.exit_code != 0
    assert isinstance(cli_res.exception, RuntimeError)

    # Restore funnel_summary for reading back later
    monkeypatch.undo()

    # 5. MCP server unhandled error path (MCPHandler.handle_request)
    from src.mcp.server_handler import MCPHandler

    mcp_secret = "MCP_SECRET_PAYLOAD_777 bearer=abc123"
    handler = MCPHandler(project_path=project, writable=True)
    mcp_boom_fn = _make_product_raiser("src.mcp.server_handler", KeyError, mcp_secret)
    monkeypatch.setattr(MCPHandler, "_do_initialize", mcp_boom_fn)
    with pytest.raises(KeyError):
        handler.handle_request("initialize", {"clientInfo": {"name": "test-client"}})

    # 6. Execution loop unhandled error path (sys.excepthook wrapper)
    loop_secret = "LOOP_SECRET_MSG_555 /var/private/db"
    loop_exc = _raise_from_product_module(
        "src.sample_loop",
        ZeroDivisionError,
        loop_secret,
        via_stdlib=False,
    )
    chained: list[tuple[type[BaseException], BaseException]] = []
    hook = wrap_excepthook(project, lambda et, ex, _tb: chained.append((et, ex)))
    hook(type(loop_exc), loop_exc, loop_exc.__traceback__)
    assert chained == [(ZeroDivisionError, loop_exc)]

    # Verify journal events & funnel_summary contain all three signatures with no secrets or external frames.
    events = [
        ev
        for ev in JournalReader(project).iter_events()
        if ev.kind == ERROR_SIGNATURE_KIND
    ]
    assert len(events) == 3

    for ev in events:
        # Payload carries only the 4 signature keys (plus writer-stamped metadata).
        sig_keys = set(ev.payload.keys()) - {
            "project",
            "writer_id",
            "build_revision",
            "copy",
        }
        assert sig_keys == {"exception_type", "module", "line", "version"}
        assert ev.payload["module"].startswith("src.")
        assert isinstance(ev.payload["line"], int) and ev.payload["line"] > 0
        assert isinstance(ev.payload["version"], str) and ev.payload["version"]

    raw_events = json.dumps([ev.payload for ev in events])
    for forbidden in (
        cli_secret,
        "CLI_SECRET_TOKEN_999",
        mcp_secret,
        "MCP_SECRET_PAYLOAD_777",
        loop_secret,
        "LOOP_SECRET_MSG_555",
        "tests.",
        "test_stats_funnel",
        "json.decoder",
    ):
        assert forbidden not in raw_events

    summary = funnel_summary(project)
    sigs = summary["error_signatures"]
    seen = {(s["exception_type"], s["module"]) for s in sigs}
    assert ("RuntimeError", "src.cli.commands_stats") in seen
    assert ("KeyError", "src.mcp.server_handler") in seen
    assert ("ZeroDivisionError", "src.sample_loop") in seen
    for s in sigs:
        assert s["count"] == 1
        assert s["line"] > 0
        assert isinstance(s["version"], str) and s["version"]
    raw_summary = json.dumps(summary)
    for forbidden in (
        "CLI_SECRET_TOKEN_999",
        "MCP_SECRET_PAYLOAD_777",
        "LOOP_SECRET_MSG_555",
        "test_stats_funnel",
    ):
        assert forbidden not in raw_summary


@verifies("COM-3077")
def test_stats_funnel_summary_and_no_project_text(tmp_path: Path) -> None:
    import src
    import src.main as main_mod
    from src.journal import get_journal

    reset_journal_cache()

    # 1. Empty project without a journal returns a valid empty summary.
    empty_project = tmp_path / "empty-proj"
    empty_project.mkdir()
    empty_summary = funnel_summary(empty_project)
    assert empty_summary["steps"] == {
        "init_completed": None,
        "mcp_connected": None,
        "pool_checked": None,
        "ui_view_opened": None,
        "first_confirmed_element": None,
    }
    assert empty_summary["pipeline_hours"] == 0.0
    assert empty_summary["stalls_and_failures"] == {}
    assert empty_summary["views"] == {}
    assert empty_summary["error_signatures"] == []
    assert empty_summary["version"] == src.__version__
    assert "-" in empty_summary["platform"]

    # 2. Populated project journal with sensitive project text planted in payloads.
    project = tmp_path / "funnel-proj"
    project.mkdir()
    (project / "project.yaml").write_text(
        "name: Secret Project Title Alpha\nkey: sample-funnel\n", encoding="utf-8"
    )
    writer = get_journal(project)
    assert writer is not None

    secrets = (
        "Secret Project Title Alpha",
        "Confidential requirement body text",
        "/Users/alice/work/secret_repo/file.py",
        "Private prompt instructions for model",
        "alice.login@corp.example",
        "prod-secret-host.internal",
        "raw exception message with password=xyz",
    )

    # First-run steps (including later duplicates to verify earliest timestamp wins)
    writer.append(
        "funnel/init-completed",
        {"title": secrets[0], "path": secrets[2], "hostname": secrets[5]},
        ts="2026-05-01T08:00:00Z",
    )
    writer.append(
        "funnel/init-completed",
        {"title": secrets[0]},
        ts="2026-05-01T08:05:00Z",
    )
    writer.append(
        "funnel/mcp-connected",
        {"client_name": "sample-client", "login": secrets[4]},
        ts="2026-05-01T08:10:00Z",
    )
    writer.append(
        "funnel/pool-accepted",
        {"login": secrets[4], "host": secrets[5]},
        ts="2026-05-01T08:15:00Z",
    )
    writer.append(
        "funnel/ui-view-opened",
        {"view_id": "graph", "title": secrets[0]},
        ts="2026-05-01T08:20:00Z",
    )
    writer.append(
        "funnel/ui-view-opened",
        {"view_id": "table", "content": secrets[1]},
        ts="2026-05-01T08:25:00Z",
    )
    writer.append(
        "funnel/ui-view-opened",
        {"view_id": "graph"},
        ts="2026-05-01T08:30:00Z",
    )
    # Unsafe view_id containing path/spaces must be dropped.
    writer.append(
        "funnel/ui-view-opened",
        {"view_id": secrets[2]},
        ts="2026-05-01T08:31:00Z",
    )
    # Non-confirmed transition should not set first_confirmed_element.
    writer.append(
        "status/transition",
        {
            "element_id": "REQ-001",
            "old_status": "draft",
            "new_status": "review",
            "content": secrets[1],
        },
        ts="2026-05-01T08:40:00Z",
    )
    # First confirmed element and a later confirmed element.
    writer.append(
        "status/transition",
        {
            "element_id": "REQ-001",
            "old_status": "review",
            "new_status": "confirmed",
            "title": secrets[0],
        },
        ts="2026-05-01T09:00:00Z",
    )
    writer.append(
        "element/changed",
        {"status": "confirmed", "title": secrets[0], "body": secrets[1]},
        ts="2026-05-01T09:30:00Z",
    )

    # Pipeline runs: overlapping run-1 (10:00-11:00) + run-2 (10:30-11:30) = 1.5h,
    # plus duration-only run-3 (1800s = 0.5h) => 2.0h total.
    writer.append(
        "run/start", {"prompt": secrets[3]}, run_id="run-1", ts="2026-05-01T10:00:00Z"
    )
    writer.append(
        "run/start", {"prompt": secrets[3]}, run_id="run-2", ts="2026-05-01T10:30:00Z"
    )
    writer.append(
        "run/end", {"path": secrets[2]}, run_id="run-1", ts="2026-05-01T11:00:00Z"
    )
    writer.append(
        "run/end", {"host": secrets[5]}, run_id="run-2", ts="2026-05-01T11:30:00Z"
    )
    writer.append(
        "run/end",
        {"duration_s": 1800, "login": secrets[4]},
        run_id="run-3",
        ts="2026-05-01T13:00:00Z",
    )

    # Stalls and failures by event kind.
    writer.append(
        "delivery/idle-pipeline-detected",
        {"reason": secrets[0]},
        ts="2026-05-01T11:05:00Z",
    )
    writer.append(
        "delivery/idle-pipeline-detected",
        {"reason": secrets[1]},
        ts="2026-05-01T11:10:00Z",
    )
    writer.append(
        "provider/rate_limited", {"account": secrets[4]}, ts="2026-05-01T11:15:00Z"
    )
    writer.append(
        "task/failed",
        {"error": secrets[6], "path": secrets[2]},
        ts="2026-05-01T11:20:00Z",
    )

    # Error signatures (duplicate + distinct; extra sensitive keys must be ignored).
    for ts in ("2026-05-01T11:25:00Z", "2026-05-01T11:26:00Z"):
        writer.append(
            ERROR_SIGNATURE_KIND,
            {
                "exception_type": "ValueError",
                "module": "src.sample_mod",
                "line": 42,
                "version": "1.2.3",
                "message": secrets[6],
                "path": secrets[2],
            },
            ts=ts,
        )
    writer.append(
        ERROR_SIGNATURE_KIND,
        {
            "exception_type": "KeyError",
            "module": "src.other_mod",
            "line": 7,
            "version": "1.2.3",
            "hostname": secrets[5],
        },
        ts="2026-05-01T11:27:00Z",
    )

    # 3. Direct funnel_summary() verification.
    summary = funnel_summary(project)
    assert summary["steps"] == {
        "init_completed": "2026-05-01T08:00:00Z",
        "mcp_connected": "2026-05-01T08:10:00Z",
        "pool_checked": "2026-05-01T08:15:00Z",
        "ui_view_opened": "2026-05-01T08:20:00Z",
        "first_confirmed_element": "2026-05-01T09:00:00Z",
    }
    assert summary["pipeline_hours"] == 2.0
    assert summary["stalls_and_failures"] == {
        "delivery/idle-pipeline-detected": 2,
        "provider/rate_limited": 1,
        "task/failed": 1,
    }
    assert summary["views"] == {"graph": 2, "table": 1}
    assert summary["error_signatures"] == [
        {
            "exception_type": "KeyError",
            "module": "src.other_mod",
            "line": 7,
            "version": "1.2.3",
            "count": 1,
        },
        {
            "exception_type": "ValueError",
            "module": "src.sample_mod",
            "line": 42,
            "version": "1.2.3",
            "count": 2,
        },
    ]
    assert summary["version"] == src.__version__
    assert isinstance(summary["platform"], str) and "-" in summary["platform"]

    raw_summary = json.dumps(summary)
    for forbidden in secrets:
        assert forbidden not in raw_summary

    # 4. CLI human-readable output: spec-editor stats funnel -p <project>
    runner = CliRunner()
    text_res = runner.invoke(main_mod.cli, ["stats", "funnel", "-p", str(project)])
    assert text_res.exit_code == 0, text_res.output
    assert "Funnel summary" in text_res.output
    assert f"version: {src.__version__}" in text_res.output
    assert f"platform: {summary['platform']}" in text_res.output
    assert "pipeline_hours: 2.0" in text_res.output
    assert "init_completed: 2026-05-01T08:00:00Z" in text_res.output
    assert "first_confirmed_element: 2026-05-01T09:00:00Z" in text_res.output
    assert "delivery/idle-pipeline-detected: 2" in text_res.output
    assert "task/failed: 1" in text_res.output
    assert "graph: 2" in text_res.output
    assert "ValueError @ src.sample_mod:42 (v1.2.3) x2" in text_res.output
    for forbidden in secrets:
        assert forbidden not in text_res.output

    # 5. CLI COM-600 --json output: spec-editor stats funnel -p <project> --json
    json_res = runner.invoke(
        main_mod.cli, ["stats", "funnel", "-p", str(project), "--json"]
    )
    assert json_res.exit_code == 0, json_res.output
    parsed = json.loads(json_res.output)
    assert parsed["ok"] is True
    assert isinstance(parsed["output"], str) and "Funnel summary" in parsed["output"]
    for key in (
        "steps",
        "pipeline_hours",
        "stalls_and_failures",
        "views",
        "error_signatures",
        "version",
        "platform",
    ):
        assert parsed[key] == summary[key]
    for forbidden in secrets:
        assert forbidden not in json_res.output


def _invoke_save_view_mode(
    repo_root: Path, base_url: str, modes: list[str]
) -> dict[str, object]:
    """Execute ``ViewSwitcher.tsx::saveViewMode`` in Node against ``base_url``."""
    import subprocess

    frontend_dir = repo_root / "packages" / "frontend"
    view_switcher_path = frontend_dir / "src" / "components" / "ViewSwitcher.tsx"
    assert view_switcher_path.is_file(), f"missing {view_switcher_path}"

    script = r"""
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const [frontendDir, viewSwitcherPath, baseUrl, modesJson] = process.argv.slice(1);
const modes = JSON.parse(modesJson);

async function loadViewSwitcher() {
  const source = fs.readFileSync(viewSwitcherPath, "utf8");
  const esbuildPath = path.join(frontendDir, "node_modules", "esbuild");
  let code;
  if (fs.existsSync(esbuildPath)) {
    const esbuild = require(esbuildPath);
    code = esbuild.transformSync(source, { loader: "tsx", format: "cjs" }).code;
  } else {
    const mod = require("node:module");
    const stripped = mod.stripTypeScriptTypes(source);
    code = stripped
      .replace(/^"use client";\s*/m, "")
      .replace(/import\s+\{[^}]*\}\s+from\s+["']@\/shell\/registry["'];?/g, "const { getRegisteredSections } = require('@/shell/registry');")
      .replace(/export\s+const\s+/g, "const ")
      .replace(/export\s+function\s+saveViewMode\b/g, "function saveViewMode")
      .replace(/export\s+function\s+/g, "function ")
      + "\nmodule.exports = { saveViewMode, VIEW_MODE_STORAGE_KEY };\n";
  }
  const exportsObj = {};
  const moduleObj = { exports: exportsObj };
  const localRequire = (spec) => {
    if (spec === "@/shell/registry") {
      return { getRegisteredSections: () => [] };
    }
    return require(spec);
  };
  const fn = vm.runInThisContext(
    "(function(exports, require, module) {\n" + code + "\n})",
    { filename: viewSwitcherPath }
  );
  fn(exportsObj, localRequire, moduleObj);
  return moduleObj.exports;
}

(async () => {
  const stored = {};
  globalThis.window = {
    localStorage: {
      getItem: (k) => (Object.prototype.hasOwnProperty.call(stored, k) ? stored[k] : null),
      setItem: (k, v) => { stored[k] = String(v); },
      removeItem: (k) => { delete stored[k]; },
    },
  };

  const realFetch = globalThis.fetch.bind(globalThis);
  const calls = [];
  const pending = [];
  globalThis.fetch = (input, init) => {
    const rawUrl = String(input);
    const targetUrl = rawUrl.startsWith("/") ? baseUrl + rawUrl : rawUrl;
    const p = realFetch(targetUrl, init).then(async (resp) => {
      const text = await resp.text();
      let parsed = null;
      try { parsed = JSON.parse(text); } catch { parsed = text; }
      calls.push({
        url: rawUrl,
        method: (init && init.method) || "GET",
        body: init && init.body ? JSON.parse(String(init.body)) : null,
        keepalive: Boolean(init && init.keepalive),
        status: resp.status,
        response: parsed,
      });
      return resp;
    });
    pending.push(p);
    return p;
  };

  const mod = await loadViewSwitcher();
  if (typeof mod.saveViewMode !== "function") {
    throw new Error("saveViewMode export not found");
  }
  for (const m of modes) {
    const before = pending.length;
    mod.saveViewMode(m);
    await Promise.all(pending.slice(before));
  }
  process.stdout.write(JSON.stringify({ stored, calls }));
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
    proc = subprocess.run(
        [
            "node",
            "-e",
            script,
            str(frontend_dir),
            str(view_switcher_path),
            base_url,
            json.dumps(modes),
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, (
        f"saveViewMode node runner failed:\nstdout={proc.stdout}\nstderr={proc.stderr}"
    )
    return json.loads(proc.stdout)


@verifies("COM-3076")
def test_first_run_step_journal_events(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os
    import threading
    from http.server import HTTPServer

    from src.cli.commands_init import init as init_cmd
    from src.hooks import ServiceContext, get_plugins
    from src.journal.first_run import (
        FIRST_RUN_INIT_KIND,
        FIRST_RUN_MCP_CONNECTED_KIND,
        FIRST_RUN_POOL_ACCEPTED_KIND,
        FIRST_RUN_POOL_REFUSED_KIND,
        FIRST_RUN_STEP_KINDS,
        FIRST_RUN_UI_VIEW_KIND,
        POOL_REFUSAL_CATEGORIES,
        classify_pool_refusal,
        record_first_run_step,
    )
    from src.mcp.server_handler import MCPHandler
    from src.mcp.server_http import _MCPHTTPHandler
    from src.storage.filesystem import shared_storage

    reset_journal_cache()
    monkeypatch.setattr("src.cli.commands_license.read_license_config", lambda: {})

    # 1. All first-run funnel kinds are registered in KNOWN_KINDS.
    assert FIRST_RUN_STEP_KINDS.issubset(KNOWN_KINDS)

    # 2. init records funnel/init-completed at the end of init.
    project = tmp_path / "first-run-proj"
    init_res = CliRunner().invoke(
        init_cmd, ["-p", str(project), "-m", "lean", "--non-interactive"]
    )
    assert init_res.exit_code == 0, init_res.output

    # 3. MCPHandler._do_initialize records funnel/mcp-connected with client_name.
    mcp_handler = MCPHandler(project_path=project, writable=True)
    init_reply = mcp_handler._do_initialize({"clientInfo": {"name": "sample-ide"}})
    assert init_reply["serverInfo"]["name"] == "spec-editor-mcp"

    # 4. Engine startup runs check_pool_configured and records pool_refused / pool_accepted
    #    with closed reason_category and no credentials, paths, or raw error messages.
    secret_path = "/Users/alice/private/local.yaml"
    secret_cred = "cred-sample-987"
    secret_acct = "acct-secret-987"

    raw_errors = [
        (
            f"{secret_path}: 'llm: models:' is empty or absent — nothing to run on",
            "empty_pool",
        ),
        (
            f"{secret_path}: 'llm: models:' declares 0 account(s) usable for coding ({secret_cred})",
            "insufficient_coding_accounts",
        ),
        (
            f"{secret_path}: account '{secret_acct}' declares neither credentials.config_dir nor credentials.token",
            "missing_credentials",
        ),
        (
            f"{secret_path}: accounts 'a' and 'b' share one credentials.config_dir",
            "duplicate_config_dir",
        ),
        (
            f"unexpected failure with {secret_cred} at {secret_path}",
            "invalid_pool_config",
        ),
    ]
    for raw_msg, expected_cat in raw_errors:
        cat = classify_pool_refusal(RuntimeError(raw_msg))
        assert cat == expected_cat
        assert cat in POOL_REFUSAL_CATEGORIES

    def _run_engine_startup_pool_check(proj: Path) -> bool:
        storage = shared_storage(proj)
        ctx = ServiceContext(
            project_path=proj,
            storage=storage,
            transport="engine",
            writable=True,
            config={},
            engine_process=True,
        )
        started_any = False
        for plugin in get_plugins():
            for svc in plugin.register_services(ctx) or []:
                if getattr(svc, "name", "").endswith("delivery-engine"):
                    started_any = True
                    svc.start()
                    try:
                        pass
                    finally:
                        svc.stop()
        return started_any

    local_yaml = project / "local.yaml"
    # 4a. Refused pool (empty_pool): no llm.models block.
    local_yaml.write_text(
        "delivery:\n  engine:\n    auto: false\n  workers:\n    auto_start: false\n",
        encoding="utf-8",
    )
    engine_available = _run_engine_startup_pool_check(project)
    repo_root = Path(__file__).resolve().parent.parent
    plugins_root = repo_root / "plugins"
    from src.hooks import get_plugins

    has_engine_plugin_dir = (
        plugins_root.is_dir()
        and any(
            d.is_dir()
            and not d.name.startswith(".")
            and d.name not in {"atlas", "bonus", "contribution_runner", "publish_cloud"}
            for d in plugins_root.iterdir()
        )
        and bool(get_plugins())
    )
    if (
        has_engine_plugin_dir
        and os.environ.get("SPEC_EDITOR_PLUGIN_PROFILE", "").strip().lower() != "oss"
    ):
        assert engine_available, (
            "expected delivery-engine service to exercise pool check"
        )

    if engine_available:
        # 4b. Refused pool (missing_credentials): account without config_dir/token.
        local_yaml.write_text(
            "delivery:\n"
            "  engine:\n"
            "    auto: false\n"
            "  workers:\n"
            "    auto_start: false\n"
            "llm:\n"
            "  models:\n"
            f"    - account_id: {secret_acct}\n"
            "      provider: claude-code\n"
            "      model: claude-sonnet-4-6\n"
            "      allowed_roles: [coding]\n",
            encoding="utf-8",
        )
        assert _run_engine_startup_pool_check(project)

        # 4c. Accepted pool: valid account with config_dir and token; neither may leak.
        local_yaml.write_text(
            "delivery:\n"
            "  engine:\n"
            "    auto: false\n"
            "  workers:\n"
            "    auto_start: false\n"
            "llm:\n"
            "  models:\n"
            "    - account_id: acct-valid-1\n"
            "      provider: claude-code\n"
            "      model: claude-sonnet-4-6\n"
            "      allowed_roles: [coding]\n"
            "      credentials:\n"
            f"        config_dir: {secret_path}\n"
            f"        token: {secret_cred}\n",
            encoding="utf-8",
        )
        assert _run_engine_startup_pool_check(project)
    else:
        # Plugin-less OSS tree has no delivery-engine service; still verify the
        # core journal helper directly in that environment.
        assert record_first_run_step(
            project,
            "pool_refused",
            reason_category=classify_pool_refusal(RuntimeError(raw_errors[0][0])),
        ) == {
            "kind": FIRST_RUN_POOL_REFUSED_KIND,
            "status": "refused",
            "reason_category": "empty_pool",
        }
        assert record_first_run_step(project, "pool_accepted") == {
            "kind": FIRST_RUN_POOL_ACCEPTED_KIND,
            "status": "accepted",
        }

    # Verify untrusted reason_category values are clamped by record_first_run_step
    # (tested on an isolated project so the main project's pool events come solely
    # from real engine startup above).
    clamp_proj = tmp_path / "clamp-proj"
    clamp_proj.mkdir()
    (clamp_proj / "project.yaml").write_text(
        "name: clamp\nkey: clamp-proj\n", encoding="utf-8"
    )
    assert record_first_run_step(
        clamp_proj,
        "pool_refused",
        reason_category=f"{secret_path} {secret_cred}",
    ) == {
        "kind": FIRST_RUN_POOL_REFUSED_KIND,
        "status": "refused",
        "reason_category": "invalid_pool_config",
    }

    # 5. Executing ViewSwitcher.tsx::saveViewMode sends POST /api/funnel/ui-view
    #    to the local server, which records funnel/ui-view-opened and rejects unsafe view_ids.
    class _TestHTTPHandler(_MCPHTTPHandler):
        def log_message(self, *args) -> None:
            pass

    _TestHTTPHandler.mcp_handler = mcp_handler
    server = HTTPServer(("127.0.0.1", 0), _TestHTTPHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        repo_root = Path(__file__).resolve().parent.parent
        ui_result = _invoke_save_view_mode(
            repo_root,
            f"http://127.0.0.1:{port}",
            ["diagram", secret_path],
        )
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)

    calls = ui_result["calls"]
    assert isinstance(calls, list) and len(calls) == 2
    assert calls[0] == {
        "url": "/api/funnel/ui-view",
        "method": "POST",
        "body": {"view_id": "diagram"},
        "keepalive": True,
        "status": 200,
        "response": {"ok": True, "view_id": "diagram", "recorded": True},
    }
    assert calls[1]["url"] == "/api/funnel/ui-view"
    assert calls[1]["method"] == "POST"
    assert calls[1]["body"] == {"view_id": secret_path}
    assert calls[1]["status"] == 400
    assert ui_result["stored"] == {"specEditor.viewMode": secret_path}

    # 6. Verify all journal events were recorded and contain no sensitive strings.
    events = [
        ev
        for ev in JournalReader(project).iter_events()
        if ev.kind in FIRST_RUN_STEP_KINDS
    ]
    by_kind: dict[str, list[dict[str, object]]] = {}
    for ev in events:
        by_kind.setdefault(ev.kind, []).append(ev.payload)

    assert FIRST_RUN_INIT_KIND in by_kind
    assert any(
        p.get("client_name") == "sample-ide"
        for p in by_kind.get(FIRST_RUN_MCP_CONNECTED_KIND, [])
    )
    refused_cats = {
        p.get("reason_category") for p in by_kind.get(FIRST_RUN_POOL_REFUSED_KIND, [])
    }
    assert "empty_pool" in refused_cats
    if engine_available:
        assert "missing_credentials" in refused_cats
    assert any(
        p.get("status") == "accepted"
        for p in by_kind.get(FIRST_RUN_POOL_ACCEPTED_KIND, [])
    )
    assert [p.get("view_id") for p in by_kind.get(FIRST_RUN_UI_VIEW_KIND, [])] == [
        "diagram"
    ]

    raw_payloads = json.dumps([ev.payload for ev in events])
    for forbidden in (secret_path, secret_cred, secret_acct, str(project)):
        assert forbidden not in raw_payloads

    # 7. funnel_summary aggregates all four first-run steps and view counts.
    summary = funnel_summary(project)
    assert summary["steps"]["init_completed"] is not None
    assert summary["steps"]["mcp_connected"] is not None
    assert summary["steps"]["pool_checked"] is not None
    assert summary["steps"]["ui_view_opened"] is not None
    assert summary["views"] == {"diagram": 1}
