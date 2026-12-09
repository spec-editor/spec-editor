import fs from "node:fs";
import path from "node:path";
import type { FullConfig, FullResult, Reporter, Suite, TestError } from "@playwright/test/reporter";

/** The full-run release threshold; individual test results remain unchanged.
 * @implements REQ-239
 */
export default class ReleaseGateReporter implements Reporter {
  private suite?: Suite;
  private config?: FullConfig;
  private errors: string[] = [];

  onBegin(config: FullConfig, suite: Suite): void {
    this.config = config;
    this.suite = suite;
  }

  onError(error: TestError): void {
    this.errors.push(error.message ?? error.value ?? "Unknown error outside a test");
  }

  async onEnd(result: FullResult): Promise<{ status: "passed" | "failed" } | undefined> {
    // Playwright swallows reporter exceptions. Explicitly fail if evaluating
    // or persisting the gate fails, even when all executed tests passed.
    try {
      return this.finish(result);
    } catch (error) {
      console.error("REQ-239 gate failed:", error);
      if (result.status === "passed" || result.status === "failed") return { status: "failed" };
    }
  }

  private finish(result: FullResult): { status: "passed" | "failed" } | undefined {
    const tests = this.suite?.allTests() ?? [];
    // Playwright outcomes count retries once and treat expected failures as
    // successful checks, just as its built-in reporters do.
    const passed = tests.filter((test) => ["expected", "flaky"].includes(test.outcome())).length;
    const failed = tests.filter((test) => test.outcome() === "unexpected");
    const unrun = tests.filter((test) => test.results.length === 0).length;
    const interrupted = tests.filter((test) => test.results.at(-1)?.status === "interrupted").length;
    const flaky = tests.filter((test) => test.outcome() === "flaky").length;
    let reason: string | undefined;
    if (result.status !== "passed" && result.status !== "failed") reason = `run ${result.status}`;
    else if (this.errors.length) reason = "errors outside tests";
    else if (!tests.length) reason = "no tests collected";
    else if (unrun || interrupted) reason = "incomplete run";
    else if (result.status === "failed" && !failed.length && !flaky) reason = "run failed outside test outcomes";
    else if (this.config?.maxFailures && failed.length >= this.config.maxFailures) reason = "stopped at maximum failures";
    else if (this.config?.failOnFlakyTests && flaky) reason = "flaky tests forbidden";
    else if (passed * 100 < tests.length * 95) reason = "below 95%";

    const accepted = reason === undefined;
    const runDir = process.env.E2E_RUN_DIR;
    if (!runDir) throw new Error("REQ-239 gate requires the run folder owned by run.sh");
    fs.writeFileSync(path.join(runDir, "release-gate.json"), JSON.stringify({
      status: result.status, accepted, reason, passed, total: tests.length,
      skipped: tests.filter((test) => test.outcome() === "skipped").length,
      unrun, interrupted, flaky, errors: this.errors,
      failures: failed.map((test) => ({
        ...test.location, title: test.title, errors: test.results.at(-1)?.errors,
      })),
    }, null, 2));

    const percent = tests.length ? (100 * passed / tests.length).toFixed(2) : "0.00";
    console.log(`REQ-239 gate: ${passed} of ${tests.length} passed (${percent}%); ${
      accepted ? ">= 95%" : `rejected: ${reason}`
    }`);
    if (failed.length) console.log(`REQ-239: ${failed.length} failing test(s) must be fixed or recorded with their cause on the element they check; see release-gate.json`);

    // Do not change Playwright's timeout/interrupt status or the runner's
    // dedicated setup-failure code (87).
    if (result.status !== "passed" && result.status !== "failed") return;
    return { status: accepted ? "passed" : "failed" };
  }
}
