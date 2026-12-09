/**
 * @implements REQ-182 -- checks:build (`npm run export`) and the e2e run that
 * verifies AC-2 share packages/frontend/.next: a `next build` started by
 * packages/e2e (run.sh / global-setup) wipes `.next/export` under a running
 * export (ENOENT rename .next/export/404.html), and the export replaces the
 * build the e2e servers serve. The command runs holding the same mkdir locks
 * as packages/e2e: runs/.run.lock (whole run, dead holder PID taken over),
 * then .e2e-build.lock (build only, stale after 15 min).
 */
import { spawnSync } from "node:child_process";
import { mkdirSync, readFileSync, rmSync, statSync, writeFileSync } from "node:fs";
import { resolve } from "node:path";

const RUN_LOCK = resolve("../e2e/runs/.run.lock");
const BUILD_LOCK = resolve(".e2e-build.lock");

function sleep(ms) {
  Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, ms);
}

function alive(pid) {
  try {
    process.kill(pid, 0);
    return true;
  } catch (e) {
    return e.code === "EPERM";
  }
}

function tryMkdir(dir) {
  try {
    mkdirSync(dir);
    return true;
  } catch (e) {
    if (e.code !== "EEXIST") throw e;
    return false;
  }
}

function acquireRunLock() {
  mkdirSync(resolve(RUN_LOCK, ".."), { recursive: true });
  while (!tryMkdir(RUN_LOCK)) {
    let holder = NaN;
    try {
      holder = Number(readFileSync(resolve(RUN_LOCK, "pid"), "utf8").trim());
    } catch {}
    if (holder > 0 && !alive(holder)) {
      rmSync(RUN_LOCK, { recursive: true, force: true });
      continue;
    }
    sleep(1000);
  }
  writeFileSync(resolve(RUN_LOCK, "pid"), `${process.pid}\n`);
}

function releaseRunLock() {
  try {
    if (readFileSync(resolve(RUN_LOCK, "pid"), "utf8").trim() === String(process.pid)) {
      rmSync(RUN_LOCK, { recursive: true, force: true });
    }
  } catch {}
}

function acquireBuildLock() {
  while (!tryMkdir(BUILD_LOCK)) {
    try {
      if (Date.now() - statSync(BUILD_LOCK).mtimeMs > 15 * 60_000) {
        rmSync(BUILD_LOCK, { recursive: true, force: true });
        continue;
      }
    } catch {
      continue;
    }
    sleep(2000);
  }
}

const [command, ...args] = process.argv.slice(2);
if (!command) throw new Error("usage: with-frontend-build-lock.mjs <command> [args...]");

let buildLockHeld = false;
process.on("exit", () => {
  if (buildLockHeld) rmSync(BUILD_LOCK, { recursive: true, force: true });
  releaseRunLock();
});
for (const signal of ["SIGINT", "SIGTERM"]) process.on(signal, () => process.exit(130));

acquireRunLock();
acquireBuildLock();
buildLockHeld = true;
const result = spawnSync(command, args, { stdio: "inherit" });
if (result.error) throw result.error;
process.exitCode = result.status ?? 1;
