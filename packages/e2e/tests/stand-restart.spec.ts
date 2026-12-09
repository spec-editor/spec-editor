import { spawn } from "node:child_process";
import { createRequire } from "node:module";
import fs from "node:fs";
import path from "node:path";
import { expect } from "@playwright/test";
import type { JSONReport } from "@playwright/test/reporter";
import { test } from "./console-guard.js";
import { killProcessGroup, trackServerPid } from "../processGroup.js";
import { allocateStandPortBase } from "../stand-ports.js";
import { REPO_ROOT } from "../stand.js";

/** @implements REQ-236 @implements REQ-237 */
test("a failed worker restarts on working ports and preserves its predecessor's log @stand-restart", async ({ stand }, testInfo) => {
  test.setTimeout(180_000);
  const runDir = path.join(stand.runDir, "stand-restart");
  fs.mkdirSync(runDir, { recursive: true });
  const logFile = path.join(runDir, "runner.log");
  const out = fs.openSync(logFile, "a");
  const cli = createRequire(import.meta.url).resolve("@playwright/test/cli");
  const base = await allocateStandPortBase(1);
  const child = spawn(process.execPath, [cli, "test", "--config", "fixtures/stand-restart/playwright.config.ts"], {
    cwd: path.join(REPO_ROOT, "packages/e2e"),
    detached: true,
    env: { ...process.env, E2E_RUN_DIR: runDir, E2E_PORT_BASE: String(base) },
    stdio: ["ignore", out, out],
  });
  fs.closeSync(out);
  if (child.pid) trackServerPid(child.pid);
  try {
    const code = await new Promise<number | null>((resolve, reject) => {
      const timer = setTimeout(() => reject(new Error(`restart runner timed out; see ${logFile}`)), 150_000);
      child.once("error", (error) => { clearTimeout(timer); reject(error); });
      child.once("exit", (code) => { clearTimeout(timer); resolve(code); });
    });
    await testInfo.attach("restart-runner", { path: logFile, contentType: "text/plain" });
    const reportFile = path.join(runDir, "results.json");
    await testInfo.attach("restart-results", { path: reportFile, contentType: "application/json" });
    const report: JSONReport = JSON.parse(fs.readFileSync(reportFile, "utf8"));
    expect(code, fs.readFileSync(logFile, "utf8")).toBe(1);
    expect(report.errors).toEqual([]);
    expect(report.stats).toMatchObject({ expected: 1, unexpected: 1, flaky: 0, skipped: 0 });
    const tests = report.suites.flatMap((suite) =>
      suite.specs.flatMap((spec) => spec.tests));
    expect(tests).toHaveLength(2);
    for (const test of tests) expect(test.results).toHaveLength(1);
    expect(tests[0].results[0].status).toBe("failed");
    expect(tests[0].results[0].errors).toHaveLength(1);
    expect(tests[0].results[0].error?.message).toContain("intentional predecessor failure");
    expect(tests[1].results[0].status).toBe("passed");

    const workers = fs.readFileSync(path.join(runDir, "workers.jsonl"), "utf8").trim().split("\n").map((row) => JSON.parse(row));
    expect(workers).toHaveLength(2);
    expect(workers[1].index).toBe(workers[0].index);
    expect(workers[1].pid).not.toBe(workers[0].pid);
    expect(workers[1].workerIndex).not.toBe(workers[0].workerIndex);
    expect(workers[1].mcpPort).not.toBe(workers[0].mcpPort);
    expect(workers[1].frontendPort).not.toBe(workers[0].frontendPort);
    expect(workers[1].mcpLog).not.toBe(workers[0].mcpLog);
    expect(workers[1].frontendLog).not.toBe(workers[0].frontendLog);
    for (const worker of workers) {
      expect(fs.readFileSync(worker.mcpLog, "utf8")).toContain("mcp_project_loaded");
      expect(fs.readFileSync(worker.frontendLog, "utf8")).toContain("Ready in");
      for (const [name, logFile] of [["mcp", worker.mcpLog], ["frontend", worker.frontendLog]]) {
        expect(path.relative(runDir, logFile)).toMatch(/^worker-0-logs\//);
        await testInfo.attach(`worker-${worker.pid}-${name}`, { path: logFile, contentType: "text/plain" });
      }
    }
  } finally {
    if (child.pid) await killProcessGroup(child.pid);
    const holderFile = path.join(runDir, "predecessor-pid");
    if (fs.existsSync(holderFile)) await killProcessGroup(Number(fs.readFileSync(holderFile, "utf8")));
  }
});
