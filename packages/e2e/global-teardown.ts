import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

/**
 * global-teardown — flips `runs/latest` to this run's folder, here rather
 * than in global-setup, so a symlink always points at a folder whose run
 * actually finished (pass or fail). The per-worker servers are stopped by
 * the `stand` worker fixture (`tests/console-guard.ts`), not here.
 */

const here = path.dirname(fileURLToPath(import.meta.url));
const RUNS_DIR = path.join(here, "runs");

export default async function globalTeardown(): Promise<void> {
  // `runs/latest` -> the run folder this invocation just used. Written by
  // playwright.config.ts into process.env.E2E_RUN_DIR (see its top-level
  // port/run-dir setup) and inherited by this (worker/setup) process.
  const runDir = process.env.E2E_RUN_DIR;
  if (runDir && fs.existsSync(runDir)) {
    const latest = path.join(RUNS_DIR, "latest");
    try {
      fs.rmSync(latest, { force: true });
      fs.symlinkSync(runDir, latest, "dir");
    } catch (e) {
      console.error(`global-teardown: failed to link runs/latest -> ${runDir}`, e);
    }
  }
}
