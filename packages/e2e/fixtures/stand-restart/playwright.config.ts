import path from "node:path";
import { defineConfig } from "@playwright/test";

const runDir = process.env.E2E_RUN_DIR!;
if (!runDir) throw new Error("run the @stand-restart regression through packages/e2e/run.sh");

// The enclosing suite has already built the production frontend. This runner
// deliberately fails one test so Playwright starts its successor in a new worker.
export default defineConfig({
  testDir: ".",
  testMatch: "worker.spec.ts",
  workers: 1,
  retries: 0,
  timeout: 60_000,
  reporter: [["json", { outputFile: path.join(runDir, "results.json") }]],
  outputDir: path.join(runDir, "test-results"),
});
