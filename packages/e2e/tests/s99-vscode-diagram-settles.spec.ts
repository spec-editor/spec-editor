/** @implements COM-2080 — the extension's diagram web view reaches one terminal state, in real VS Code. */
import { test, expect } from "@playwright/test";
import { createRequire } from "node:module";
import { spawnSync } from "node:child_process";
import path from "node:path";
import fs from "node:fs";
import { fileURLToPath } from "node:url";

const require = createRequire(import.meta.url);
const extension = fileURLToPath(new URL("../../vscode-extension/", import.meta.url));

test("VS Code diagram view settles to drawn or the empty state with no console error @diagram-settles", async ({}, testInfo) => {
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
  test.setTimeout(480_000);
  const build = spawnSync("npm", ["run", "compile"], { cwd: extension, encoding: "utf8" });
  expect(build.status, build.stdout + build.stderr).toBe(0);
  const root = testInfo.outputPath("vscode");
  fs.mkdirSync(root, { recursive: true });
  const report = await runMode(executable, root, false);
  const screenshot = path.join(root, "without-plugin/settle_diagram_view.png");
  expect(fs.existsSync(screenshot), "diagram screenshot is written").toBe(true);
  await testInfo.attach("settled diagram view", { path: screenshot, contentType: "image/png" });
  expect(report.failures, "diagram scenario must pass without console errors").toEqual([]);
  expect(report.consoleErrors ?? []).toEqual([]);
  expect(["drawn", "empty"]).toContain(report.diagramState);
});
