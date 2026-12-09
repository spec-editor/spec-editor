import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, beforeEach, expect, it } from "vitest";
import type { FullConfig, FullResult, Suite, TestCase, TestResult } from "@playwright/test/reporter";
import SummaryReporter from "./reporters/summary-reporter.js";

let runDir: string;
let reporter: SummaryReporter;
beforeEach(() => {
  runDir = fs.mkdtempSync(path.join(os.tmpdir(), "e2e-summary-"));
  reporter = new SummaryReporter({ runDir });
});
afterEach(() => fs.rmSync(runDir, { recursive: true, force: true }));

function begin(total: number) {
  reporter.onBegin({} as FullConfig, { allTests: () => Array(total) } as Suite);
}

function finish(id: number, status: TestResult["status"]) {
  reporter.onTestEnd({
    id: String(id), title: `scenario ${id}`, location: { file: "checks.spec.ts", line: id, column: 1 },
    parent: { project: () => ({ name: "e2e" }) },
  } as TestCase, { status, attachments: [] } as unknown as TestResult);
}

function summary(status: FullResult["status"] = "passed") {
  reporter.onEnd({ status } as FullResult);
  return fs.readFileSync(path.join(runDir, "summary.md"), "utf8");
}

/** @implements REQ-239 */
it("keeps skipped tests in the 95 percent threshold denominator and names the specs", () => {
  begin(20);
  for (let i = 1; i < 20; i++) finish(i, "passed");
  finish(20, "skipped");
  const text = summary();
  expect(text).toContain("Passed: 19/20 (95.00%); failed: 0; skipped: 1");
  expect(text).toContain("| checks.spec.ts:20 | scenario 20 | e2e | skipped |");
});

it("counts timeouts, interruptions and unrun tests without inflating retry totals", () => {
  begin(5);
  finish(1, "failed");
  finish(1, "passed");
  finish(2, "timedOut");
  finish(3, "interrupted");
  finish(4, "failed");
  const text = summary("failed");
  expect(text).toContain("Passed: 1/5 (20.00%); failed: 2; skipped: 0; interrupted: 1; unrun: 1.");
  expect(text.match(/\| scenario 1 \|/g)).toHaveLength(1);
});

it("does not report a passing percentage when setup prevented execution", () => {
  const text = summary("failed");
  expect(text).toContain("Run status: failed");
  expect(text).toContain("No tests executed; pass rate unavailable.");
  expect(text).not.toContain("100.00%");
});
