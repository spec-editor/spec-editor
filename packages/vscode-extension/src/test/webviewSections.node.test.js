/** @implements COM-2022 — prove the smoke's error and coverage checks fail closed. */
"use strict";
const { test } = require("node:test");
const assert = require("node:assert/strict");
const { EventEmitter } = require("node:events");
const { assertCoverage, consoleGuard } = require("./webview-sections-test");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { spawnSync } = require("node:child_process");
const { prepareProject } = require("./webview-sections-run");
const { seedIncrementalTree, treeLoads } = require("./tree-incremental-test");

// Exercise the real fixture and write dispatcher without requiring a desktop
// or a loopback listener, so identity failures are caught before the UI smoke.
for (const withPlugins of [true, false]) {
  test(`native tree seed passes project identity guards ${withPlugins ? "with" : "without"} plugins`, async (t) => {
    const root = fs.mkdtempSync(path.join(os.tmpdir(), "se-tree-seed-"));
    t.after(() => fs.rmSync(root, { recursive: true, force: true }));
    const repo = path.resolve(__dirname, "../../../..");
    const project = path.join(root, "project");
    const env = {
      ...process.env,
      SPEC_EDITOR_HOME: path.join(root, "home"),
      SPEC_EDITOR_PROJECT: project,
      SPEC_EDITOR_PROJECT_KEY: "se",
      SPEC_EDITOR_LOOP_STATE_DIR: path.join(root, "loops"),
      SPEC_EDITOR_PROFILE: withPlugins ? "" : "oss",
      SPEC_EDITOR_PLUGINS_PATH: withPlugins ? path.join(repo, "plugins") : "",
      VSCODE_SMOKE_PROJECT: project,
    };
    prepareProject(project, env);
    const requests = [];
    const fetch = t.mock.method(globalThis, "fetch", async (_url, options) => {
      requests.push({ body: JSON.parse(options.body), headers: options.headers });
      return { ok: true, json: async () => ({ result: { content: [{ text: '{"status":"ok","events":[],"truncated":false}' }] } }) };
    });
    await seedIncrementalTree(8088, project);
    await treeLoads(8088, project);
    fetch.mock.restore();
    const result = spawnSync(process.env.SPEC_EDITOR_TEST_PYTHON || path.join(repo, ".venv/bin/python"), ["-c", `
import json, os, sys
from pathlib import Path
from src.tracing import bind_process_project
from src.config.project_identity import ensure_project_identity
from src.config.project_registry import project_show, registry_home
from src.mcp.server import MCPHandler

project = Path(os.environ["VSCODE_SMOKE_PROJECT"]).resolve()
bind_process_project(project)
assert project_show(registry_home(), "se")["path"] == str(project)
ensure_project_identity(project, home_dir=registry_home())
handler = MCPHandler(project_path=project, project_key="se")
requests = json.load(sys.stdin)
assert len(requests) == 4
for request in requests:
    params = request["body"]["params"]
    args = params["arguments"]
    refusal = handler.guard_write_project(params["name"], request["headers"]["X-Project-Key"], args["project_path"])
    assert refusal is None, refusal
    response = handler.handle_request(request["body"]["method"], params)
    assert not response.get("isError"), response
    payload = json.loads(response["content"][0]["text"])
    assert not payload.get("error") and payload.get("status") != "error", payload
    if params["name"] == "journal_query":
        assert payload["truncated"] is False
        assert payload["events"]
        assert [e["ts"] for e in payload["events"]] == sorted(e["ts"] for e in payload["events"])
storage = handler._get_state(str(project))["storage"]
assert storage.read_element("COM-88001").parent == "MOD-88001"
assert storage.read_element("COM-88002").parent == "COM-88001"
assert storage.read_element("MOD-88001").children == ["COM-88001"]
assert storage.read_element("COM-88001").children == ["COM-88002"]
`], { cwd: repo, env, input: JSON.stringify(requests), encoding: "utf8", timeout: 60_000 });
    assert.ifError(result.error);
    assert.equal(result.status, 0, result.stdout + result.stderr);
  });
}

test("a new registered menu view cannot be silently omitted", () => {
  assertCoverage(["inbox", "diagram"], ["inbox", "diagram"]);
  assert.throws(() => assertCoverage(["inbox", "diagram", "new-plugin-view"], ["inbox", "diagram"]), /new-plugin-view/);
  assert.throws(() => assertCoverage([], []), /No registered/);
});

test("startup, resource/CSP and late section console errors all fail the smoke", () => {
  const context = new EventEmitter();
  let section = "(load)";
  const guard = consoleGuard(context, () => section);
  guard.assertClean();
  const emit = (text) => context.emit("console", {
    type: () => "error", text: () => text, location: () => ({ url: "vscode-webview://test/index.html" }),
  });
  emit("startup exception");
  section = "observability";
  emit("Refused to load script because it violates Content Security Policy");
  section = "inbox";
  emit("Failed to load resource: 404");
  assert.throws(() => guard.assertClean(), /startup exception/);
  assert.match(guard.errors.join("\n"), /observability: Refused/);
  assert.match(guard.errors.join("\n"), /inbox: Failed to load resource/);
  guard.dispose();
  assert.equal(context.listenerCount("console"), 0);
  assert.equal(context.listenerCount("weberror"), 0);
});

test("only VS Code's forwarded Node deprecation warnings are not section errors", () => {
  const context = new EventEmitter();
  const guard = consoleGuard(context, () => "(load)");
  const emit = (text) => context.emit("console", {
    type: () => "error", text: () => text, location: () => ({ url: "vscode-file://vscode-app/workbench.desktop.main.js" }),
  });
  emit("%c[Extension Host] %c(node:1) [DEP0169] DeprecationWarning: `url.parse()` behavior is not standardized");
  guard.assertClean();
  emit("%c[Extension Host] %cTypeError: Cannot read properties of undefined");
  assert.throws(() => guard.assertClean(), /TypeError/);
  guard.dispose();
});

test("uncaught exceptions and rejected promises fail even without console.error", () => {
  const context = new EventEmitter();
  const guard = consoleGuard(context, () => "interaction");
  context.emit("weberror", { error: () => new Error("unhandled rejection") });
  assert.throws(() => guard.assertClean(), /unhandled rejection/);
  guard.dispose();
});
