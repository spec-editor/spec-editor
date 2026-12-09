/**
 * @implements COM-2022
 * Real VS Code + the current built webview + an isolated, real MCP project,
 * with directory plugins enabled and then with the OSS profile. No skips.
 * npm run test-sections (working tree). Requires a desktop or Xvfb.
 * @implements COM-2097
 * @implements COM-2021
 * @implements COM-2024
 * With SPEC_EDITOR_VSIX=<file> the smoke installs that .vsix (built from the
 * pinned build) into a clean extensions dir, as a user would, and runs it
 * instead of the working tree; make test-e2e-vscode builds and runs it.
 */
"use strict";
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const net = require("node:net");
const { spawn, spawnSync } = require("node:child_process");
const { once } = require("node:events");
const assert = require("node:assert/strict");
const { createHash } = require("node:crypto");
const { resolveCliArgsFromVSCodeExecutablePath } = require("@vscode/test-electron");
const { _electron: electron } = require("playwright-core");
const { selectVscodeBuild } = require("./selectVscodeBuild");
const { ensureWebviewBundle } = require("./ensureWebviewBundle");
const { consoleGuard, smokeSections } = require("./webview-sections-test");
const { RELOAD_INTERVAL_MS, seedIncrementalTree, smokeIncrementalTree } = require("./tree-incremental-test");

const EXTENSION = path.resolve(__dirname, "../..");
const REPO = path.resolve(EXTENSION, "../..");
// @implements COM-2077 -- a verify copy of the tree has no .venv (it is not
// copied); there the verifier puts the project's venv first on PATH.
const VENV_PYTHON = path.join(REPO, ".venv/bin/python");
const PYTHON = process.env.SPEC_EDITOR_TEST_PYTHON || (fs.existsSync(VENV_PYTHON) ? VENV_PYTHON : "python3");
const VSIX = process.env.SPEC_EDITOR_VSIX ? path.resolve(process.env.SPEC_EDITOR_VSIX) : "";
const pause = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

function freePort() {
  return new Promise((resolve, reject) => {
    const server = net.createServer();
    server.once("error", (error) => reject(new Error(`VS Code smoke needs a loopback listener: ${error.message}`)));
    server.listen(0, "127.0.0.1", () => {
      const port = server.address().port;
      server.close((error) => error ? reject(error) : resolve(port));
    });
  });
}

function command(executable, args, cwd, env = process.env) {
  const result = spawnSync(executable, args, { cwd, env, stdio: "inherit", timeout: 300_000 });
  if (result.error) throw result.error;
  if (result.status !== 0) throw new Error(`${executable} ${args.join(" ")} exited ${result.status}`);
}

function prepareProject(project, env) {
  command(PYTHON, [path.join(REPO, "scripts/e2e_fixture.py"), project], REPO, env);
  // Register the isolated fixture before the server records its ports. A
  // port-only entry has no path and makes identity validation refuse warmup.
  command(PYTHON, ["-c",
    "import os; from pathlib import Path; " +
    "from src.config.project_registry import register_project, registry_home; " +
    "register_project(registry_home(), 'se', Path(os.environ['VSCODE_SMOKE_PROJECT']), home=True)"], REPO, env);
}

// @implements COM-2097 -- only the shared-cache test-electron build; null (with
// vscodeSkipReason) when it is missing. Callers skip, never fall back.
let skipReason = "";
async function vscodeExecutable() {
  const { executable, skip } = selectVscodeBuild();
  skipReason = skip || "";
  return executable || null;
}
const vscodeSkipReason = () => skipReason;

async function waitForServer(child, port, log) {
  const deadline = Date.now() + 90_000;
  while (Date.now() < deadline) {
    if (child.spawnFailure) throw child.spawnFailure;
    if (child.exitCode !== null || child.signalCode !== null) throw new Error(`MCP exited; see ${log}`);
    try {
      const res = await fetch(`http://127.0.0.1:${port}/capabilities`, { signal: AbortSignal.timeout(1000) });
      if (res.ok) return await res.json();
    } catch { /* the owned child is still starting */ }
    await pause(200);
  }
  throw new Error(`MCP did not start in 90s; see ${log}`);
}

async function stopServer(child) {
  if (!child || !child.pid) return;
  const running = child.exitCode === null && child.signalCode === null;
  const closed = running ? once(child, "exit") : Promise.resolve();
  const signal = (name) => {
    try {
      if (process.platform === "win32") child.kill(name);
      else process.kill(-child.pid, name);
    } catch (error) { if (error.code !== "ESRCH") throw error; }
  };
  signal("SIGTERM");
  if (!running) return;
  const timer = setTimeout(() => signal("SIGKILL"), 5000);
  try { await closed; } finally { clearTimeout(timer); }
}

async function findWebview(window) {
  const deadline = Date.now() + 60_000;
  while (Date.now() < deadline) {
    for (const frame of window.frames()) {
      try {
        if (await frame.evaluate(() => !!window.__specEditor)) return frame;
      } catch { /* frame navigated while loading */ }
    }
    await pause(100);
  }
  throw new Error(`Webview never loaded; frames: ${window.frames().map((frame) => frame.url()).join(", ")}`);
}

async function runMode(executablePath, root, withPlugins, { treeOnly = false } = {}) {
  // @implements COM-2098 -- no ENOENT for the webview bundle in a verify copy.
  if (!VSIX) ensureWebviewBundle(EXTENSION);
  const mode = withPlugins ? "with-plugin" : "without-plugin";
  const runDir = path.join(root, mode);
  const project = path.join(runDir, "project");
  const home = path.join(runDir, "home");
  fs.mkdirSync(runDir, { recursive: true });
  // VS Code listens on <user-data-dir>/<version>-main.sock and quits before
  // its first window when that path exceeds the 103-byte macOS socket limit,
  // which runDir under the checkout does. The profile lives in a short temp dir.
  const userData = fs.mkdtempSync(path.join(os.tmpdir(), "se-vsc-"));
  // Application-scoped settings belong to the profile: in workspace settings
  // VS Code reports "can be written only into User settings" as a console
  // error. A fresh profile also opens the Chat secondary side bar, which
  // squeezes the webview below the UI's 900 px drawer breakpoint. Only current
  // values: VS Code migrates a legacy one (autoUpdate false -> "off") by saving
  // settings.json during load, and under load that save's extension-host
  // participant logs "Aborted onWillSaveTextDocument-event after 1750ms".
  fs.mkdirSync(path.join(userData, "User"));
  fs.writeFileSync(path.join(userData, "User/settings.json"), JSON.stringify({
    "security.workspace.trust.enabled": false,
    "workbench.startupEditor": "none",
    "workbench.secondarySideBar.defaultVisibility": "hidden",
    "extensions.autoUpdate": "off",
    "update.mode": "none",
  }, null, 2));
  const port = await freePort();
  const env = {
    ...process.env,
    SPEC_EDITOR_HOME: home,
    SPEC_EDITOR_PROJECT: project,
    SPEC_EDITOR_PROJECT_KEY: "se",
    SPEC_EDITOR_LOOP_STATE_DIR: path.join(runDir, "loops"),
    SPEC_EDITOR_PROFILE: withPlugins ? "" : "oss",
    SPEC_EDITOR_PLUGINS_PATH: withPlugins ? path.join(REPO, "plugins") : "",
    SPEC_EDITOR_LOG_LEVEL: "INFO",
    VSCODE_SMOKE_PROJECT: project,
    VSCODE_SMOKE_PORT: String(port),
  };
  delete env.ELECTRON_RUN_AS_NODE;
  delete env.VSCODE_IPC_HOOK;
  delete env.VSCODE_IPC_HOOK_CLI;
  const report = { mode, project, port, failures: [], screenshots: {} };
  if (VSIX) {
    report.operation = "COM-2024.smoke_built_vsix";
    report.vsix = VSIX;
    report.vsixSha256 = createHash("sha256").update(fs.readFileSync(VSIX)).digest("hex");
  }
  let server, app, guard;
  let section = "(load)";
  console.log(`\nVS Code webview sections: ${mode}`);
  try {
    prepareProject(project, env);
    fs.mkdirSync(path.join(project, ".vscode"), { recursive: true });
    fs.writeFileSync(path.join(project, ".vscode/settings.json"), JSON.stringify({
      "specEditor.mcpPort": port,
      "specEditor.mcpMode": "docker",
      "specEditor.pythonPath": PYTHON,
      "specEditor.autoStartMcp": true,
      "specEditor.treeReloadIntervalMs": RELOAD_INTERVAL_MS,
    }, null, 2));
    const log = path.join(runDir, "mcp.log");
    const logFd = fs.openSync(log, "w");
    try {
      server = spawn(PYTHON, ["-u", "-c",
        "import os; from src.mcp.server import mcp_server; " +
        "mcp_server(path=os.environ['VSCODE_SMOKE_PROJECT'], transport='http', " +
        "port=int(os.environ['VSCODE_SMOKE_PORT']), host='127.0.0.1', key='se')"],
      { cwd: REPO, env, detached: process.platform !== "win32", stdio: ["ignore", logFd, logFd] });
      server.on("error", (error) => { server.spawnFailure = error; });
    } finally { fs.closeSync(logFd); }
    const caps = await waitForServer(server, port, log);
    await seedIncrementalTree(port, project);
    const manifests = (caps.plugins || []).filter((p) => p.ui?.manifest_url);
    report.expectedPlugins = [];
    for (const plugin of manifests) {
      const res = await fetch(new URL(plugin.ui.manifest_url, `http://127.0.0.1:${port}`));
      if (!res.ok) throw new Error(`Plugin manifest returned ${res.status}`);
      report.expectedPlugins.push((await res.json()).name);
    }
    if (withPlugins !== (report.expectedPlugins.length > 0)) {
      throw new Error(`${mode}: server UI plugins were ${JSON.stringify(report.expectedPlugins)}`);
    }
    const extensionsDir = path.join(runDir, "extensions");
    if (VSIX) {
      const [cli, ...cliArgs] = resolveCliArgsFromVSCodeExecutablePath(executablePath);
      command(cli, [...cliArgs, `--user-data-dir=${userData}`, `--extensions-dir=${extensionsDir}`,
        "--install-extension", VSIX, "--force"], REPO, env);
    }
    app = await electron.launch({
      executablePath, env, cwd: REPO, timeout: 60_000,
      args: [project, ...(VSIX ? [] : [`--extensionDevelopmentPath=${EXTENSION}`, "--disable-extensions"]),
        `--user-data-dir=${userData}`,
        `--extensions-dir=${extensionsDir}`,
        "--disable-workspace-trust", "--skip-welcome",
        "--skip-release-notes", "--disable-updates", "--disable-telemetry"],
    });
    guard = consoleGuard(app.context(), () => `${mode}/${section}`);
    const window = await app.firstWindow();
    window.setDefaultTimeout(15_000);
    await window.setViewportSize({ width: 1440, height: 1000 });
    await window.locator(".monaco-workbench").waitFor();
    section = "apply_tree_update";
    try { await smokeIncrementalTree(window, { port, project, runDir, report }); }
    catch (error) {
      report.failures.push(`apply_tree_update: ${error.stack || error}`);
      await window.screenshot({ path: path.join(runDir, "tree-incremental-failure.png") });
    }
    if (treeOnly) {
      guard.assertClean();
      return report;
    }
    await window.keyboard.press("F1");
    await window.locator(".quick-input-widget input").fill(">Spec Editor: View Diagram");
    await window.locator(".quick-input-list .monaco-list-row").filter({ hasText: "Spec Editor: View Diagram" }).first().waitFor();
    await window.keyboard.press("Enter");
    const frame = await findWebview(window);
    await smokeSections(frame, {
      expectedPlugins: report.expectedPlugins, report,
      onSection: (id) => { section = id; },
      screenshot: async (id) => {
        // @implements COM-2024 -- fail on editor error toasts as well as webview errors.
        const toasts = window.locator('.notifications-toasts .notification-list-item:has(.codicon-error):visible');
        assert.equal(await toasts.count(), 0, `VS Code error toast: ${await toasts.allTextContents()}`);
        const file = path.join(runDir, `${id}.png`);
        await window.screenshot({ path: file });
        report.screenshots[id] = path.relative(root, file);
      },
    });
    guard.assertClean();
  } catch (error) {
    report.failures.push(error.stack || String(error));
    if (app) {
      const window = app.windows()[0];
      if (window) await window.screenshot({ path: path.join(runDir, "failure.png") }).catch(() => {});
    }
  } finally {
    if (guard) {
      report.consoleErrors = guard.errors;
      if (guard.errors.length && !report.failures.length) report.failures.push("Console errors in webview");
      guard.dispose();
    }
    try {
      if (app) await app.close();
    } finally {
      await stopServer(server);
      fs.rmSync(userData, { recursive: true, force: true });
      fs.writeFileSync(path.join(runDir, "sections.json"), JSON.stringify(report, null, 2) + "\n");
    }
  }
  return report;
}

/** @implements COM-2024 -- attach every section screenshot to a portable HTML report. */
function writeSmokeReport(root, results) {
  const escape = (value) => String(value).replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  })[c]);
  const sections = results.map((result) => {
    for (const id of new Set([...(result.registered || []), ...(result.opened || [])])) {
      const file = result.screenshots?.[id];
      if (!file || !fs.existsSync(path.join(root, file)) || fs.statSync(path.join(root, file)).size === 0) {
        result.failures.push(`Missing screenshot: ${id}`);
      }
    }
    const images = Object.entries(result.screenshots || {}).map(([id, file]) =>
      `<figure><figcaption>${escape(id)}</figcaption><a href="${escape(file)}"><img src="${escape(file)}" alt="${escape(id)}" style="max-width:100%"></a></figure>`).join("\n");
    return `<section><h2>${escape(result.mode)}</h2><p>${escape(result.vsix || "Working tree")}</p><pre>${escape(result.failures.join("\n"))}</pre>${images}</section>`;
  });
  fs.writeFileSync(path.join(root, "results.json"), JSON.stringify(results, null, 2) + "\n");
  fs.writeFileSync(path.join(root, "report.html"),
    `<!doctype html><meta charset="utf-8"><title>COM-2024 webview smoke</title><h1>Webview section screenshots</h1>${sections.join("\n")}`);
}

async function main() {
  if (process.argv.includes("--built-vsix") && !VSIX) {
    throw new Error("COM-2024.smoke_built_vsix requires SPEC_EDITOR_VSIX; run make test-e2e-vscode PINNED_BUILD=/path/to/build");
  }
  if (VSIX && !fs.existsSync(VSIX)) throw new Error(`SPEC_EDITOR_VSIX not found: ${VSIX}`);
  await freePort(); // Fail clearly before downloading VS Code or building plugins.
  fs.mkdirSync(path.join(EXTENSION, ".vscode-test"), { recursive: true });
  const root = fs.mkdtempSync(path.join(EXTENSION, ".vscode-test/sections-"));
  console.log(`Smoke artifacts: ${root}`);
  // Use each installed plugin's own build command, so a stale plugin bundle
  // cannot make a current webview test pass.
  const pluginsDir = path.join(REPO, "plugins");
  if (!fs.existsSync(pluginsDir)) throw new Error("The with-plugin smoke requires a checkout with a real UI plugin");
  for (const entry of fs.readdirSync(pluginsDir, { withFileTypes: true })) {
    if (!entry.isDirectory()) continue;
    for (const relative of [entry.name, path.join(entry.name, "ui")]) {
      const dir = path.join(pluginsDir, relative);
      const manifest = path.join(dir, "package.json");
      if (!fs.existsSync(manifest)) continue;
      const pkg = JSON.parse(fs.readFileSync(manifest, "utf8"));
      const script = relative === entry.name ? "build:plugin" : "build";
      if (pkg.scripts?.[script]) command("npm", ["run", script], dir);
    }
  }
  const executable = await vscodeExecutable();
  if (!executable) throw new Error(vscodeSkipReason());
  if (VSIX) console.log(`Smoke runs the installed .vsix: ${VSIX}`);
  const results = [];
  for (const withPlugins of [true, false]) {
    // A failing mode never prevents the other mode from being exercised.
    try { results.push(await runMode(executable, root, withPlugins)); }
    catch (error) { results.push({ mode: withPlugins ? "with-plugin" : "without-plugin", failures: [error.stack] }); }
  }
  writeSmokeReport(root, results);
  const failures = results.flatMap((result) => result.failures.map((failure) => `${result.mode}: ${failure}`));
  if (failures.length) throw new Error(`${failures.join("\n")}\nArtifacts: ${root}`);
  const opened = results.map((result) => `${result.mode} ${result.opened.length}`).join(", ");
  console.log(`${VSIX ? "COM-2024.smoke_built_vsix" : "smoke_webview_sections"} passed: every menu section opened with no console error (${opened}). Screenshots: ${path.join(root, "report.html")}`);
}

if (require.main === module) main().catch((error) => { console.error(error); process.exitCode = 1; });
module.exports = { freePort, prepareProject, runMode, vscodeExecutable, vscodeSkipReason, writeSmokeReport };
