/**
 * @implements COM-2144
 * Real VS Code + two registered projects in an isolated installation home.
 * A prompt sent to the Spec Editor chat participant in window B lands as a
 * source in B and none in A; in an unregistered workspace nothing is written
 * and the chat names the registering command. Fails on any console error;
 * attaches a screenshot per window. npm run test-chat-capture (needs a
 * desktop or Xvfb and the shared-cache test-electron build; skips otherwise).
 */
"use strict";
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { spawn } = require("node:child_process");
const assert = require("node:assert/strict");
const { _electron: electron } = require("playwright-core");
const { consoleGuard } = require("./webview-sections-test");
const { ensureWebviewBundle } = require("./ensureWebviewBundle");
const { freePort, vscodeExecutable, vscodeSkipReason } = require("./webview-sections-run");

const EXTENSION = path.resolve(__dirname, "../..");
const REPO = path.resolve(EXTENSION, "../..");
const VENV_PYTHON = path.join(REPO, ".venv/bin/python");
const PYTHON = process.env.SPEC_EDITOR_TEST_PYTHON || (fs.existsSync(VENV_PYTHON) ? VENV_PYTHON : "python3");
const REGISTER_COMMAND = "spec-editor init";
const pause = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

function run(args, env) {
  const { spawnSync } = require("node:child_process");
  const result = spawnSync(PYTHON, args, { cwd: REPO, env, stdio: "inherit", timeout: 300_000 });
  if (result.error || result.status !== 0) throw result.error || new Error(`${args.join(" ")} exited ${result.status}`);
}

async function waitForServer(port) {
  const deadline = Date.now() + 90_000;
  while (Date.now() < deadline) {
    try {
      if ((await fetch(`http://127.0.0.1:${port}/capabilities`, { signal: AbortSignal.timeout(1000) })).ok) return;
    } catch { /* still starting */ }
    await pause(200);
  }
  throw new Error(`MCP on ${port} did not start in 90s`);
}

function stop(child) {
  try { process.kill(-child.pid, "SIGTERM"); } catch { /* already gone */ }
}

/** Every file under the project's sources aspect that contains the text. */
function sourcesContaining(project, text) {
  const hits = [];
  const walk = (dir) => {
    if (!fs.existsSync(dir)) return;
    for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
      const file = path.join(dir, entry.name);
      if (entry.isDirectory()) walk(file);
      else if (fs.readFileSync(file, "utf8").includes(text)) hits.push(file);
    }
  };
  walk(path.join(project, "aspects", "sources"));
  return hits;
}

/** Open a window on `folder`, send `prompt` to the participant, return the reply text. */
async function sendPrompt(executable, runDir, name, folder, mcpPort, env, prompt) {
  const userData = fs.mkdtempSync(path.join(os.tmpdir(), "se-vsc-"));
  fs.mkdirSync(path.join(userData, "User"));
  fs.writeFileSync(path.join(userData, "User/settings.json"), JSON.stringify({
    "security.workspace.trust.enabled": false,
    "workbench.startupEditor": "none",
    "extensions.autoUpdate": "off",
    "update.mode": "none",
  }, null, 2));
  // specEditor.mcpPort deliberately names project A's server in every window:
  // routing must come from the registry, not from this setting.
  fs.mkdirSync(path.join(folder, ".vscode"), { recursive: true });
  fs.writeFileSync(path.join(folder, ".vscode/settings.json"), JSON.stringify({
    "specEditor.mcpPort": mcpPort,
    "specEditor.mcpMode": "docker",
    "specEditor.pythonPath": PYTHON,
    "specEditor.autoStartMcp": false,
  }, null, 2));
  let app, guard;
  const screenshot = path.join(runDir, `${name}.png`);
  try {
    app = await electron.launch({
      executablePath: executable, env, cwd: REPO, timeout: 60_000,
      args: [folder, `--extensionDevelopmentPath=${EXTENSION}`, "--disable-extensions",
        `--user-data-dir=${userData}`, `--extensions-dir=${path.join(runDir, "extensions")}`,
        "--disable-workspace-trust", "--skip-welcome", "--skip-release-notes",
        "--disable-updates", "--disable-telemetry"],
    });
    guard = consoleGuard(app.context(), () => name);
    const window = await app.firstWindow();
    window.setDefaultTimeout(30_000);
    await window.setViewportSize({ width: 1440, height: 1000 });
    await window.locator(".monaco-workbench").waitFor();
    await window.keyboard.press("F1");
    await window.locator(".quick-input-widget input").fill(">Chat: Open Chat");
    await window.locator(".quick-input-list .monaco-list-row").first().waitFor();
    await window.keyboard.press("Enter");
    const input = window.locator(".interactive-input-part .monaco-editor textarea").first();
    await input.waitFor();
    await input.fill(`@spec ${prompt}`);
    await window.keyboard.press("Enter");
    const reply = window.locator(".interactive-response").last();
    await reply.getByText(/Captured as|not a registered/).waitFor();
    const text = await reply.innerText();
    await window.screenshot({ path: screenshot });
    guard.assertClean();
    return { text, screenshot };
  } finally {
    if (guard) guard.dispose();
    if (app) await app.close();
    fs.rmSync(userData, { recursive: true, force: true });
  }
}

async function main() {
  const executable = await vscodeExecutable();
  if (!executable) { console.log(`SKIP chat capture: ${vscodeSkipReason()}`); return; }
  ensureWebviewBundle(EXTENSION);
  fs.mkdirSync(path.join(EXTENSION, ".vscode-test"), { recursive: true });
  const root = fs.mkdtempSync(path.join(EXTENSION, ".vscode-test/chat-capture-"));
  const home = path.join(root, "home");
  const projects = { a: path.join(root, "a"), b: path.join(root, "b") };
  const plain = path.join(root, "plain");
  fs.mkdirSync(plain, { recursive: true });
  const ports = { a: await freePort(), b: await freePort() };
  const base = {
    ...process.env, SPEC_EDITOR_HOME: home, SPEC_EDITOR_PROFILE: "oss", SPEC_EDITOR_PLUGINS_PATH: "",
    SPEC_EDITOR_LOOP_STATE_DIR: path.join(root, "loops"), SPEC_EDITOR_LOG_LEVEL: "INFO",
  };
  delete base.ELECTRON_RUN_AS_NODE;
  delete base.VSCODE_IPC_HOOK;
  delete base.VSCODE_IPC_HOOK_CLI;
  delete base.SPEC_EDITOR_PROJECT;
  delete base.SPEC_EDITOR_PROJECT_KEY;
  const servers = [];
  try {
    for (const key of ["a", "b"]) {
      run([path.join(REPO, "scripts/e2e_fixture.py"), projects[key]], base);
      run(["-c", "import sys; from pathlib import Path; " +
        "from src.config.project_registry import register_project, registry_home; " +
        "register_project(registry_home(), sys.argv[1], Path(sys.argv[2]), home=(sys.argv[1] == 'a'))",
      key, projects[key]], base);
    }
    // Record each project's own MCP port, as `spec-editor init` does.
    const registryFile = path.join(home, "projects.json");
    const registry = JSON.parse(fs.readFileSync(registryFile, "utf8"));
    for (const key of ["a", "b"]) registry[key].ports = { ...registry[key].ports, mcp: ports[key] };
    fs.writeFileSync(registryFile, JSON.stringify(registry, null, 2));
    for (const key of ["a", "b"]) {
      const log = fs.openSync(path.join(root, `mcp-${key}.log`), "w");
      servers.push(spawn(PYTHON, ["-u", "-c",
        "import os; from src.mcp.server import mcp_server; " +
        "mcp_server(path=os.environ['P'], transport='http', port=int(os.environ['PORT']), host='127.0.0.1', key=os.environ['K'])"],
      { cwd: REPO, env: { ...base, P: projects[key], PORT: String(ports[key]), K: key, SPEC_EDITOR_PROJECT: projects[key], SPEC_EDITOR_PROJECT_KEY: key },
        detached: true, stdio: ["ignore", log, log] }));
      fs.closeSync(log);
      await waitForServer(ports[key]);
    }

    const promptB = `capture-b-${Date.now()}`;
    const inB = await sendPrompt(executable, root, "window-b", projects.b, ports.a, base, promptB);
    assert.match(inB.text, /Captured as/, inB.text);
    assert.equal(sourcesContaining(projects.b, promptB).length, 1, "prompt must land once in B");
    assert.deepEqual(sourcesContaining(projects.a, promptB), [], "prompt must not land in A");

    const promptPlain = `capture-plain-${Date.now()}`;
    const inPlain = await sendPrompt(executable, root, "window-unregistered", plain, ports.a, base, promptPlain);
    assert.ok(inPlain.text.includes(REGISTER_COMMAND), `chat must name ${REGISTER_COMMAND}: ${inPlain.text}`);
    for (const key of ["a", "b"]) assert.deepEqual(sourcesContaining(projects[key], promptPlain), []);
    assert.deepEqual(fs.readdirSync(plain).filter((n) => n !== ".vscode"), [], "nothing is written in the workspace");

    fs.writeFileSync(path.join(root, "results.json"), JSON.stringify({
      screenshots: [inB.screenshot, inPlain.screenshot].map((f) => path.relative(root, f)),
    }, null, 2));
    console.log(`COM-2144 chat capture passed. Screenshots: ${root}`);
  } finally {
    for (const server of servers) stop(server);
  }
}

if (require.main === module) main().catch((error) => { console.error(error); process.exitCode = 1; });
