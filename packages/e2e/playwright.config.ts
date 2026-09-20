import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { defineConfig } from "@playwright/test";

/**
 * Every invocation gets its own timestamped folder under `runs/` — this is
 * decided here, at config-load time (not inside `globalSetup`), because
 * the `reporter`/`outputDir` options below are themselves static config:
 * by the time `globalSetup` runs, the HTML reporter has already been told
 * where to write. `process.env.E2E_RUN_DIR` carries the chosen folder to
 * `global-setup.ts`/`global-teardown.ts` and to every test — Playwright
 * forks worker processes inheriting the parent's environment, so a plain
 * `process.env` assignment made here is visible everywhere else without
 * an extra file round-trip.
 */
const here = path.dirname(fileURLToPath(import.meta.url));

/*
 * Playwright loads this config file independently in more than one Node
 * process per run (the main test-runner process AND each worker process,
 * since a worker reconstructs its config from the file rather than over
 * IPC). Each load re-executes this top-level code, so computing `new
 * Date()` unconditionally would mint a *different* stamp — and a
 * different `runs/<stamp>/` folder — per process. `E2E_RUN_DIR` is
 * therefore only ever computed once: the first process to load this
 * config wins, and every later load (worker forks inherit `process.env`
 * at fork time) reuses that same value instead of overwriting it.
 */
let RUN_DIR = process.env.E2E_RUN_DIR;
if (!RUN_DIR) {
  const stamp = new Date()
    .toISOString()
    .replace(/T/, "_")
    .replace(/:/g, "-")
    .replace(/\..+Z$/, "");
  RUN_DIR = path.join(here, "runs", stamp);
  fs.mkdirSync(RUN_DIR, { recursive: true });
  process.env.E2E_RUN_DIR = RUN_DIR;
}

export default defineConfig({
  globalSetup: "./global-setup.ts",
  globalTeardown: "./global-teardown.ts",
  testDir: "./tests",
  workers: 1,
  fullyParallel: false,
  timeout: 5 * 60 * 1000,
  expect: { timeout: 15_000 },
  retries: 0,
  reporter: [
    ["list"],
    ["html", { open: "never", outputFolder: path.join(RUN_DIR, "report") }],
    ["./reporters/summary-reporter.ts", { runDir: RUN_DIR }],
  ],
  outputDir: path.join(RUN_DIR, "test-results"),
  /*
   * Two projects with the same specs-shape, different jobs:
   *   - `e2e`  — the actual checks (`tests/`), screenshot only on failure,
   *     trace kept on failure for debugging.
   *   - `demo` — the same flows filmed (`demos/`). Trace/video MUST stay
   *     off here: Playwright's own tracing runs its own screencast, and
   *     when it's on, `page.screencast` silently gets ITS frame size
   *     instead of the one we asked for (800x450 instead of 1920x1080) —
   *     see `packages/e2e-kit/README.md`'s pitfall #4. `run.sh --demo`
   *     selects this project.
   *
   * The `replay` project (a plugin's replay bundles under `replays/<id>/`)
   * is plugin-owned and lives in that plugin's own Playwright config
   * instead — this suite never has any `replays/` of its own.
   */
  projects: [
    { name: "e2e", testDir: "./tests", use: { screenshot: "only-on-failure", trace: "retain-on-failure" } },
    {
      name: "demo",
      testDir: "./demos",
      use: {
        screenshot: "off",
        trace: "off",
        video: "off",
        viewport: { width: 1920, height: 1080 },
      },
      // Filming is a single continuous pass per scenario — chapters and
      // overlays are timed against real waits, and a second parallel demo
      // fighting the same MCP/frontend server for CPU would make every
      // recording stutter. (Global `workers: 1` above already serializes
      // everything; this repeats the intent at the project level.)
      fullyParallel: false,
    },
  ],
  use: {
    viewport: { width: 1440, height: 900 },
  },
});
