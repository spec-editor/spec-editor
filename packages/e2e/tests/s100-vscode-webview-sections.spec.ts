/** @implements COM-2022 — every webview menu section opens in real VS Code, with and without the plugin, with no console error. */
import { test, expect } from "@playwright/test";
import { createRequire } from "node:module";
import { spawnSync } from "node:child_process";
import path from "node:path";
import fs from "node:fs";
import { fileURLToPath } from "node:url";

const require = createRequire(import.meta.url);
const extension = fileURLToPath(new URL("../../vscode-extension/", import.meta.url));

for (const [mode, withPlugins] of [["with-plugin", true], ["without-plugin", false]] as const) {
  test(`VS Code webview opens every menu section ${mode} with no console error @webview-sections`, async ({}, testInfo) => {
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
    const report = await runMode(executable, root, withPlugins);
    await testInfo.attach("sections journal", { body: JSON.stringify(report, null, 2), contentType: "application/json" });
    expect(report.failures, "no section raises a console error").toEqual([]);
    expect(report.opened.length, "sections were opened").toBeGreaterThan(0);
    expect(fs.existsSync(path.join(root, mode))).toBe(true);
  });
}
