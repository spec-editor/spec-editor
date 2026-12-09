import { spawnSync } from "node:child_process";
import fs from "node:fs";
import net from "node:net";
import path from "node:path";
import { fileURLToPath } from "node:url";
import type { FullConfig } from "@playwright/test";
import { pythonBin, REPO_ROOT, remotePorts } from "./stand.js";
import { pruneRuns } from "./prune-runs.js";
import { allocateStandPortBase } from "./stand-ports.js";

/**
 * global-setup — builds the frontend's production bundle ONCE per
 * `npx playwright test` invocation and records which build was tested. It
 * starts no server and builds no project: every Playwright worker gets its own
 * stand (fixture project copy, MCP server, frontend, run folder) from the
 * worker fixture in `tests/console-guard.ts` (@implements REQ-220), and the specs
 * take ports and project from that fixture — there is no global ports file.
 * The workers' `next start` all serve the `.next` built here, read-only.
 *
 * This is the OSS shell's setup: only the MCP server + frontend, since this
 * suite's scenarios never touch the plugin SDK demo page.
 */

const here = path.dirname(fileURLToPath(import.meta.url));

/** run.sh exits with this code when global setup failed (MOD-011.classify_verify_environment). */
export const SETUP_FAILED_MARKER = "E2E_SETUP_FAILED:";
export const SETUP_ERROR_PATH = path.join(here, ".setup-error");

/** @implements MOD-011.classify_verify_environment (COM-1028) -- report a
 * blocked local server once, instead of retrying stand startup for every test. */
async function checkLoopbackBinding(): Promise<void> {
  const server = net.createServer();
  await new Promise<void>((resolve, reject) => {
    server.once("error", (error) => reject(new Error(
      `local e2e stands require permission to listen on 127.0.0.1: ${error.message}`,
    )));
    server.listen(0, "127.0.0.1", () => server.close((error) => error ? reject(error) : resolve()));
  });
}

/** Ask an installed build provider for its frontend input hash. */
function frontendHash(): string | null {
  const code =
    "from src.mcp.system_tools import handle_system_command; " +
    "result = handle_system_command({'command': 'frontend_build_hash', 'project_path': '.'}); " +
    "print(result.get('frontend_hash') or '')";
  const r = spawnSync(pythonBin(), ["-c", code], {
    cwd: REPO_ROOT,
    encoding: "utf8",
    env: { ...process.env, SPEC_EDITOR_PLUGINS_PATH: path.join(REPO_ROOT, "plugins") },
  });
  return r.status === 0 ? r.stdout.trim() || null : null;
}

function runSetup(): void {
  // @implements REQ-122 -- a remote stand is already built and running.
  if (remotePorts()) return;
  const runDir = process.env.E2E_RUN_DIR as string;
  fs.mkdirSync(runDir, { recursive: true });

  // @implements COM-799 -- production build, never `next dev`: a dev server
  // watches the shared working tree and outlives the run when orphaned.
  // 24.10: the build is skipped when the frontend inputs are unchanged since the
  // last successful build, and builds run one at a time -- parallel runs raced
  // on the shared .next (ENOENT .next/server/pages-manifest.json) and every run
  // spent 1-2 CPU-minutes rebuilding the same inputs.
  const hash = frontendHash();
  const buildLog = path.join(runDir, "frontend-build.log");
  if (hash && builtHash() === hash) {
    fs.writeFileSync(buildLog, `skipped: the production build of frontend_hash ${hash} is current\n`);
  } else {
    withBuildLock(() => {
      if (hash && builtHash() === hash) {
        fs.writeFileSync(buildLog, `skipped: built by a parallel run while waiting (frontend_hash ${hash})\n`);
        return;
      }
      const build = spawnSync("npm", ["run", "build"], {
        cwd: FRONTEND_DIR,
        env: process.env,
        encoding: "utf8",
      });
      fs.writeFileSync(buildLog, `${build.stdout}\n${build.stderr}`);
      if (build.status !== 0) {
        throw new Error(`frontend production build failed (exit ${build.status}); see ${buildLog}`);
      }
      if (hash) fs.writeFileSync(BUILT_HASH, `${hash}\n`);
    });
  }
  // @implements COM-1556 @implements COM-1558 -- the run records which build it tested (always
  // a production build, never `next dev`) and that build's frontend_hash,
  // when the cycle plugin that owns the hash is importable.
  fs.writeFileSync(
    path.join(runDir, "tested-build.json"),
    JSON.stringify({ mode: "production", frontend_hash: hash, build_dir: ".next" }, null, 2),
  );
}

const FRONTEND_DIR = path.join(REPO_ROOT, "packages", "frontend");
const BUILD_LOCK = path.join(FRONTEND_DIR, ".e2e-build.lock");
const BUILT_HASH = path.join(FRONTEND_DIR, ".next", ".e2e-built-hash");

/** The frontend_hash of the last successful build in .next, or "" when there is none. */
function builtHash(): string {
  if (!fs.existsSync(path.join(FRONTEND_DIR, ".next", "BUILD_ID"))) return "";
  try {
    return fs.readFileSync(BUILT_HASH, "utf8").trim();
  } catch {
    return "";
  }
}

/** Run ``fn`` holding the shared-tree build lock (an atomic mkdir); a lock older than 15 min is stale. */
function withBuildLock(fn: () => void): void {
  const deadline = Date.now() + 20 * 60_000;
  for (;;) {
    try {
      fs.mkdirSync(BUILD_LOCK);
      break;
    } catch (e) {
      if ((e as NodeJS.ErrnoException).code !== "EEXIST") throw e;
      try {
        if (Date.now() - fs.statSync(BUILD_LOCK).mtimeMs > 15 * 60_000) {
          fs.rmSync(BUILD_LOCK, { recursive: true, force: true });
          continue;
        }
      } catch {
        continue;
      }
      if (Date.now() > deadline) throw new Error("frontend build lock held for over 20 minutes");
      Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, 2000);
    }
  }
  try {
    fn();
  } finally {
    fs.rmSync(BUILD_LOCK, { recursive: true, force: true });
  }
}

/**
 * @implements MOD-011.classify_verify_environment (COM-1028) -- a setup crash prints ONE
 * marker line with the first line of the error and leaves it in
 * `.setup-error`, so run.sh can exit with its dedicated code (87).
 */
export default async function globalSetup(config: FullConfig): Promise<void> {
  try {
    if (!remotePorts()) await checkLoopbackBinding();
    // @implements REQ-297 -- old run folders are pruned on every harness start.
    pruneRuns(path.join(here, "runs"), { current: process.env.E2E_RUN_DIR });
    runSetup();
    if (!remotePorts()) {
      // One range per invocation, inherited by all workers. Copies of the
      // repository can verify concurrently without sharing ports (REQ-200).
      const requested = process.env.E2E_PORT_BASE;
      process.env.E2E_PORT_BASE = String(await allocateStandPortBase(
        config.workers, requested === undefined ? undefined : Number(requested),
      ));
    }
  } catch (e) {
    const msg = e instanceof Error ? e.message : String(e);
    const first = (msg.split("\n").find((l) => l.trim()) ?? "setup failed").trim();
    fs.writeFileSync(SETUP_ERROR_PATH, first + "\n");
    console.log(`${SETUP_FAILED_MARKER} ${first}`);
    throw e;
  }
}
