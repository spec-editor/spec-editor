import fs from "node:fs";
import path from "node:path";
import type { FullConfig, FullResult, Reporter, Suite, TestCase, TestResult } from "@playwright/test/reporter";

/**
 * Writes `<runDir>/summary.md` — one row per test: scenario, project
 * (`e2e`/`demo`), status, and (for demo tests only) the video/poster/
 * duration `demos/*.spec.ts` attach via `testInfo.attach(...)` after
 * `film.stop()` (see `tests/helpers.ts`'s `step` and the demo specs
 * themselves — attachment names `demo-video`/`demo-poster`/`demo-seconds`;
 * `demo-video-vertical` would join them too, but every demo now passes
 * `vertical: false` via `demos/demo-helpers.ts`'s `filmOptions` — owner
 * decision, 2026-09-19: videos are filmed only for the web version, so
 * `attachFilm`'s `if (result.vertical)` branch never fires and that
 * attachment name never actually appears).
 *
 * A reporter (not `global-teardown.ts`) is what has access to every test's
 * result — `globalTeardown` only gets the static `FullConfig`.
 */
export default class SummaryReporter implements Reporter {
  private runDir: string;
  private total = 0;
  private rows = new Map<string, {
    file: string;
    scenario: string;
    project: string;
    status: string;
    video: string | null;
    poster: string | null;
    seconds: string | null;
  }>();

  /** @implements REQ-239 -- CLI-added reporters use the runner's own output folder. */
  constructor(options: { runDir?: string } = {}) {
    const runDir = options.runDir ?? process.env.E2E_RUN_DIR;
    if (!runDir) throw new Error("The e2e summary requires a run folder");
    this.runDir = runDir;
  }

  onBegin(_config: FullConfig, suite: Suite): void {
    this.total = suite.allTests().length;
  }

  onTestEnd(test: TestCase, result: TestResult): void {
    // Video/poster are looked up by the scenario id (the demo spec file's
    // basename, e.g. "s1-trace-map") directly under `runDir`, NOT via the
    // `demo-video`/`demo-poster` attachments' `.path` — `testInfo.attach()`
    // copies its file into `test-results/.../attachments/`, and that copy
    // is not what the contract means by "the video lives at runs/<timestamp>/<id>.mp4".
    // The attachments still exist (for the HTML report to embed inline);
    // this reporter just doesn't use their path.
    const id = path.basename(test.location.file).replace(/\.spec\.ts$/, "");
    const videoPath = path.join(this.runDir, `${id}.mp4`);
    const posterPath = path.join(this.runDir, `${id}.jpg`);
    const secondsAttachment = result.attachments.find((a) => a.name === "demo-seconds");

    this.rows.set(test.id, {
      file: `${path.basename(test.location.file)}:${test.location.line}`,
      scenario: test.title,
      project: test.parent.project()?.name ?? "?",
      status: result.status,
      video: fs.existsSync(videoPath) ? path.relative(this.runDir, videoPath) : null,
      poster: fs.existsSync(posterPath) ? path.relative(this.runDir, posterPath) : null,
      seconds: secondsAttachment?.body ? secondsAttachment.body.toString("utf8") : null,
    });
  }

  onEnd(result: FullResult): void {
    const lines: string[] = [];
    lines.push("# e2e run summary");
    lines.push("");
    lines.push(`Run folder: \`${this.runDir}\``);
    lines.push("");
    // @implements REQ-239 -- skipped and unrun tests remain in the denominator;
    // a setup failure with no results never claims a passing percentage.
    const rows = [...this.rows.values()];
    const passed = rows.filter((row) => row.status === "passed").length;
    const failed = rows.filter((row) => row.status === "failed" || row.status === "timedOut").length;
    const skipped = rows.filter((row) => row.status === "skipped").length;
    const interrupted = rows.filter((row) => row.status === "interrupted").length;
    lines.push(`Run status: ${result.status}`);
    if (this.total > 0) {
      lines.push(`Passed: ${passed}/${this.total} (${(100 * passed / this.total).toFixed(2)}%); failed: ${failed}; skipped: ${skipped}; interrupted: ${interrupted}; unrun: ${Math.max(0, this.total - rows.length)}.`);
    } else {
      lines.push("No tests executed; pass rate unavailable.");
    }
    lines.push("");
    // @implements COM-1558 -- record_tested_build: which frontend build the run
    // tested and that build's frontend_hash, as written by global-setup.
    let tested = "unknown (no tested-build.json)";
    try {
      const b = JSON.parse(
        fs.readFileSync(path.join(this.runDir, "tested-build.json"), "utf8"),
      );
      tested = `${b.mode} (${b.build_dir}), frontend_hash ${b.frontend_hash ?? "unavailable"}`;
    } catch {
      // setup failed before the build was recorded
    }
    lines.push(`Tested build: ${tested}`);
    lines.push("");
    lines.push("| Spec | Scenario | Project | Status | Video | Poster | Seconds |");
    lines.push("|---|---|---|---|---|---|---|");
    for (const row of rows) {
      lines.push(
        `| ${row.file} | ${row.scenario} | ${row.project} | ${row.status} | ${row.video ?? "—"} | ${
          row.poster ?? "—"
        } | ${row.seconds ?? "—"} |`,
      );
    }
    lines.push("");
    fs.mkdirSync(this.runDir, { recursive: true });
    fs.writeFileSync(path.join(this.runDir, "summary.md"), lines.join("\n"));
  }
}
