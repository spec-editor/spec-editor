/** @implements COM-2077, COM-2078 — the extension's native tree, in real VS Code. */
import { test, expect } from "@playwright/test";
import { createRequire } from "node:module";
import { spawnSync } from "node:child_process";
import path from "node:path";
import fs from "node:fs";
import { fileURLToPath } from "node:url";

const require = createRequire(import.meta.url);
const extension = fileURLToPath(new URL("../../vscode-extension/", import.meta.url));

test("VS Code applies MCP updates to an expanded tree with bounded reloads @tree-incremental-update", async ({}, testInfo) => {
  // @implements COM-2022 -- the harness needs the extension's dev dependencies; load it here, not at collection.
  let harness: { runMode: any; vscodeExecutable: any; vscodeSkipReason: any };
  try {
    harness = require("../../vscode-extension/src/test/webview-sections-run.js");
  } catch (error) {
    test.skip(true, `VS Code test harness cannot be resolved: ${(error as Error).message}`);
    return;
  }
  const { runMode, vscodeExecutable, vscodeSkipReason } = harness;
  // @implements COM-2097 -- test-electron build from the shared cache only; skip when missing.
  const executable = await vscodeExecutable();
  test.skip(!executable, vscodeSkipReason());
  // Three watcher waits of up to 60 s each (REQ-239) plus the fixed pauses.
  test.setTimeout(360_000);
  const build = spawnSync("npm", ["run", "compile"], { cwd: extension, encoding: "utf8" });
  expect(build.status, build.stdout + build.stderr).toBe(0);
  const root = testInfo.outputPath("vscode");
  fs.mkdirSync(root, { recursive: true });
  const report = await runMode(executable, root, false, { treeOnly: true });
  const screenshot = path.join(root, "without-plugin/tree-incremental-update.png");
  if (fs.existsSync(screenshot)) await testInfo.attach("expanded native spec tree", { path: screenshot, contentType: "image/png" });
  const failureScreenshot = path.join(root, "without-plugin/tree-incremental-failure.png");
  if (fs.existsSync(failureScreenshot)) await testInfo.attach("native tree failure", { path: failureScreenshot, contentType: "image/png" });
  await testInfo.attach("tree journal", { body: JSON.stringify(report, null, 2), contentType: "application/json" });
  expect(report.failures, "native tree scenario must pass without console errors").toEqual([]);
  expect(report.consoleErrors ?? [], "native tree scenario must produce no console errors").toEqual([]);
  expect(report.treeIncrementalUpdate).toBe("passed");
  expect(fs.existsSync(screenshot), "tree incremental update screenshot must be written").toBe(true);
  expect(fs.statSync(screenshot).size, "tree incremental update screenshot must be non-empty").toBeGreaterThan(0);
});
