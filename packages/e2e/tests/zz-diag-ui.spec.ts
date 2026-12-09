import { spawn, spawnSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { pythonBin, REPO_ROOT } from "../stand.js";

/**
 * The page served by the `spec-editor ui` command gets
 * `window.__SPEC_EDITOR_MCP_PORT__` injected, so its MCP calls reach the
 * project's MCP server and not the page URL: a call answers 200, the console
 * has no error and no toast is shown.
 *
 * Follows COM-2251: the MCP server answers browser calls only from the web UI
 * port in the project's record, and the stand's own frontend holds that port
 * for the worker project; a `--port 0` page was refused at the CORS
 * preflight. So the command serves a project of its own in an isolated
 * installation: init records its ports (COM-2056), and `spec-editor ui` binds
 * the recorded UI port and starts the project's MCP server on the recorded
 * MCP port (COM-1340). A failure dumps the page's requests and console.
 *
 * @implements REQ-115
 * @implements REQ-435
 */
test("DIAG ui page", async ({ browser }, testInfo) => {
  test.setTimeout(300_000);
  // Follows REQ-115: serve the real production page built by global setup.
  // Preparing its static files also works in verification snapshots without
  // Git metadata and never rebuilds the .next used by the running stand.
  const frontend = path.join(REPO_ROOT, "packages", "frontend");
  const bundle = testInfo.outputPath("ui-bundle");
  fs.mkdirSync(path.join(bundle, "_next"), { recursive: true });
  fs.copyFileSync(path.join(frontend, ".next", "server", "pages", "index.html"), path.join(bundle, "index.html"));
  fs.symlinkSync(path.join(frontend, ".next", "static"), path.join(bundle, "_next", "static"), "dir");

  const root = fs.mkdtempSync(path.join(os.tmpdir(), "se-diag-ui-"));
  const home = path.join(root, "home");
  const projectDir = path.join(root, "project");
  fs.mkdirSync(home, { recursive: true });
  fs.mkdirSync(projectDir, { recursive: true });
  const env: NodeJS.ProcessEnv = { ...process.env, HOME: home };
  for (const name of Object.keys(env)) if (name.startsWith("SPEC_EDITOR_")) delete env[name];

  const init = spawnSync(
    pythonBin(),
    ["-m", "src.main", "init", "--non-interactive", "--methodology", "waterfall", "-p", projectDir],
    { cwd: REPO_ROOT, env, encoding: "utf8", timeout: 120_000 },
  );
  expect(init.status, `${init.stdout}\n${init.stderr}`).toBe(0);
  const registry = JSON.parse(fs.readFileSync(path.join(home, ".spec-editor", "projects.json"), "utf8"));
  const record = Object.values(registry).find((r: any) => r && r.path === fs.realpathSync(projectDir)) as any;
  expect(record?.ports?.mcp, "project record with recorded ports").toBeTruthy();
  const mcpPort: number = record.ports.mcp;

  const ui = spawn(
    pythonBin(),
    ["-m", "src.main", "ui", "--no-open", "-p", projectDir],
    { cwd: REPO_ROOT, env: { ...env, SPEC_EDITOR_FRONTEND_DIR: bundle } },
  );
  const uiExited = new Promise<void>((resolve) => ui.once("exit", () => resolve()));
  const diag: string[] = [];
  let uiOut = "";
  ui.stderr.on("data", (c) => { uiOut += String(c); });
  ui.stdout.on("data", (c) => { uiOut += String(c); });
  // The stand's project headers would name another project; this page sends its own key.
  const context = await browser.newContext();
  try {
    const url = await new Promise<string>((resolve, reject) => {
      let out = "";
      const timer = setTimeout(() => reject(new Error(`spec-editor ui printed no URL: ${out}`)), 120_000);
      ui.stderr.on("data", (chunk) => { out += String(chunk); });
      ui.stdout.on("data", (chunk) => {
        out += String(chunk);
        // The started MCP server shares this output; its own URL ends in /mcp.
        const found = out.match(/http:\/\/127\.0\.0\.1:(\d+)(?![\d/])/);
        if (found) {
          clearTimeout(timer);
          resolve(`http://127.0.0.1:${found[1]}`);
        }
      });
      ui.on("exit", (code) => reject(new Error(`spec-editor ui exited with ${code}: ${out}`)));
    });
    expect(Number(new URL(url).port)).toBe(record.ports.ui);

    const page = await context.newPage();
    page.on("console", (m) => diag.push(["DIAG console", m.type(), m.text().slice(0, 300)].join(" ")));
    page.on("request", (r) => diag.push(["DIAG req", r.method(), r.url()].join(" ")));
    page.on("requestfailed", (r) => diag.push(["DIAG failed", r.method(), r.url(), r.failure()?.errorText].join(" ")));
    page.on("response", (r) => diag.push(["DIAG resp", r.status(), r.url()].join(" ")));
    page.on("pageerror", (e) => diag.push("DIAG pageerror " + e.message.slice(0, 300)));
    diag.push(`DIAG url ${url} mcpPort ${mcpPort} out ${uiOut.slice(0, 800)}`);
    diag.push("DIAG head " + fs.readFileSync(path.join(bundle, "index.html"), "utf8").slice(0, 1200));
    const consoleErrors: string[] = [];
    page.on("console", (msg) => {
      if (msg.type() === "error") consoleErrors.push(msg.text());
    });
    const mcpCall = page.waitForResponse(
      (res) => new URL(res.url()).port === String(mcpPort) && res.request().method() === "POST",
      { timeout: 30_000 },
    );
    await page.goto(url, { waitUntil: "load" });
    const response = await mcpCall.catch(async (e) => { diag.push("DIAG body " + (await page.content()).slice(0, 1500)); throw new Error(diag.filter((l) => !(l.includes("_next/static") && (l.startsWith("DIAG req") || l.startsWith("DIAG resp 200")))).join("\n").slice(0, 12000)); });

    expect(await page.evaluate(() => (window as unknown as { __SPEC_EDITOR_MCP_PORT__?: number }).__SPEC_EDITOR_MCP_PORT__)).toBe(mcpPort);
    expect(response.status()).toBe(200);
    await expect(page.locator('.toast-error, [role="alert"]:not(#__next-route-announcer__)')).toHaveCount(0);
    expect(consoleErrors).toEqual([]);

    const screenshot = path.join(testInfo.outputDir, "spec-editor-ui-command.png");
    await page.screenshot({ path: screenshot });
    await testInfo.attach("spec-editor-ui-command", { path: screenshot, contentType: "image/png" });
  } finally {
    await context.close();
    // Ctrl-C stops both servers (COM-1340); wait for them before removing the project.
    const running = () => ui.exitCode === null && ui.signalCode === null;
    if (running()) ui.kill("SIGINT");
    await Promise.race([uiExited, new Promise((resolve) => setTimeout(resolve, 15_000))]);
    if (running()) ui.kill("SIGKILL");
    fs.rmSync(root, { recursive: true, force: true, maxRetries: 10, retryDelay: 200 });
  }
});
