import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

/**
 * global-teardown — kills the MCP server + `next dev` started by
 * `global-setup.ts`, found by PID (written to `.fixture/ports.json`) rather
 * than an in-memory handle: `globalSetup` and `globalTeardown` are loaded as
 * two separate modules, and a PID on disk survives that split without
 * relying on Node's module cache keeping a live process reference around
 * for the whole run.
 *
 * Runs the last "newest run" bookkeeping too — flips `runs/latest` to this
 * run's folder — here rather than in `global-setup.ts`, so a symlink to a
 * folder always ends up pointing at a folder whose run actually finished
 * (pass or fail; `globalTeardown` runs either way).
 */

const here = path.dirname(fileURLToPath(import.meta.url));
const FIXTURE_DIR = path.join(here, ".fixture");
const PORTS_PATH = path.join(FIXTURE_DIR, "ports.json");
const RUNS_DIR = path.join(here, "runs");

function killIfAlive(pid: number | undefined): void {
  if (!pid) return;
  try {
    process.kill(pid, "SIGTERM");
  } catch {
    // ESRCH — already dead. Nothing to do.
  }
}

export default async function globalTeardown(): Promise<void> {
  if (fs.existsSync(PORTS_PATH)) {
    try {
      const ports = JSON.parse(fs.readFileSync(PORTS_PATH, "utf8")) as {
        mcpPid?: number;
        frontendPid?: number;
        sdkPid?: number;
      };
      killIfAlive(ports.frontendPid);
      killIfAlive(ports.mcpPid);
      killIfAlive(ports.sdkPid);
    } catch (e) {
      console.error("global-teardown: failed to parse .fixture/ports.json", e);
    }
  }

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
