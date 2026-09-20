import fs from "node:fs";
import path from "node:path";
import type { FullResult, Reporter, TestCase, TestResult } from "@playwright/test/reporter";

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
  private rows: Array<{
    scenario: string;
    project: string;
    status: string;
    video: string | null;
    poster: string | null;
    seconds: string | null;
  }> = [];

  constructor(options: { runDir: string }) {
    this.runDir = options.runDir;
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

    this.rows.push({
      scenario: test.title,
      project: test.parent.project()?.name ?? "?",
      status: result.status,
      video: fs.existsSync(videoPath) ? path.relative(this.runDir, videoPath) : null,
      poster: fs.existsSync(posterPath) ? path.relative(this.runDir, posterPath) : null,
      seconds: secondsAttachment?.body ? secondsAttachment.body.toString("utf8") : null,
    });
  }

  onEnd(_result: FullResult): void {
    const lines: string[] = [];
    lines.push("# e2e run summary");
    lines.push("");
    lines.push(`Run folder: \`${this.runDir}\``);
    lines.push("");
    lines.push("| Scenario | Project | Status | Video | Poster | Seconds |");
    lines.push("|---|---|---|---|---|---|");
    for (const row of this.rows) {
      lines.push(
        `| ${row.scenario} | ${row.project} | ${row.status} | ${row.video ?? "—"} | ${
          row.poster ?? "—"
        } | ${row.seconds ?? "—"} |`,
      );
    }
    lines.push("");
    fs.mkdirSync(this.runDir, { recursive: true });
    fs.writeFileSync(path.join(this.runDir, "summary.md"), lines.join("\n"));
  }
}
