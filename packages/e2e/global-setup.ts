import { spawn, spawnSync } from "node:child_process";
import fs from "node:fs";
import http from "node:http";
import net from "node:net";
import path from "node:path";
import { fileURLToPath } from "node:url";
import type { FullConfig } from "@playwright/test";

/**
 * global-setup — builds the fixture project, then starts the MCP server
 * (HTTP transport) and the frontend's `next dev` against it, the same way
 * `tests/test_e2e_views.py` does in this repo (see that file's module
 * docstring): spawn both as subprocesses, poll for readiness, hand the
 * browser `window.__SPEC_EDITOR_MCP_PORT__` rather than relying on
 * `next dev`'s own `/api/mcp` rewrite (which bakes in `SPEC_MCP_PORT` at
 * request time and can't be pointed at a port chosen after the rewrite
 * config loaded).
 *
 * Two things that only run ONCE per `npx playwright test` invocation
 * (never per test file, never per project when several are selected in one
 * run): the fixture build and the two server processes. `run.sh` always
 * invokes exactly one project (`e2e` or `demo`) per call, so in practice
 * this runs once per `./run.sh` / `./run.sh --demo` call.
 *
 * State handed to tests: `.fixture/ports.json` — `{ mcpPort, frontendPort,
 * baseUrl, mcpPid, frontendPid }` — read by `tests/helpers.ts`'s
 * `readPorts()`. PIDs (not in-memory references) are how
 * `global-teardown.ts` finds the processes to kill: `globalSetup`/
 * `globalTeardown` are two separate module instances, and a PID surviving
 * on disk is simpler to reason about than hoping Node's module cache keeps
 * a live reference across them.
 *
 * This is the OSS shell's setup: only the MCP server + `next dev`, since
 * this suite's scenarios (S1, S15's Spec half, S16) never touch the Pro
 * SDK demo page. A plugin's own e2e global-setup is the
 * counterpart — it also starts a second static server for the SDK demo
 * page S13 needs.
 */

const here = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(here, "..", "..");
const FIXTURE_DIR = path.join(here, ".fixture");
const PROJECT_DIR = path.join(FIXTURE_DIR, "project");
export const PORTS_PATH = path.join(FIXTURE_DIR, "ports.json");

function freePort(): Promise<number> {
  return new Promise((resolve, reject) => {
    const srv = net.createServer();
    srv.on("error", reject);
    srv.listen(0, "127.0.0.1", () => {
      const addr = srv.address();
      const port = addr && typeof addr === "object" ? addr.port : 0;
      srv.close(() => resolve(port));
    });
  });
}

/** Mirrors `tests/test_e2e_views.py::_wait_for_http` — poll until something
 * answers, rather than trusting a fixed boot delay. */
function waitForHttp(port: number, timeoutMs: number): Promise<void> {
  const deadline = Date.now() + timeoutMs;
  return new Promise((resolve, reject) => {
    const attempt = () => {
      const req = http.get({ host: "127.0.0.1", port, path: "/", timeout: 1500 }, (res) => {
        res.resume();
        resolve();
      });
      req.on("error", retry);
      req.on("timeout", () => {
        req.destroy();
        retry();
      });
    };
    const retry = () => {
      if (Date.now() > deadline) {
        reject(new Error(`nothing answered on 127.0.0.1:${port}/ within ${timeoutMs}ms`));
        return;
      }
      setTimeout(attempt, 300);
    };
    attempt();
  });
}

function buildFixture(): void {
  fs.rmSync(FIXTURE_DIR, { recursive: true, force: true });
  fs.mkdirSync(FIXTURE_DIR, { recursive: true });
  const py = path.join(REPO_ROOT, ".venv", "bin", "python");
  const script = path.join(REPO_ROOT, "scripts", "e2e_fixture.py");
  const result = spawnSync(py, [script, PROJECT_DIR], {
    cwd: REPO_ROOT,
    encoding: "utf8",
  });
  if (result.status !== 0) {
    throw new Error(
      `scripts/e2e_fixture.py failed (exit ${result.status}):\n${result.stderr || result.stdout}`,
    );
  }
}

/** Spawns `child`, tees its stdout/stderr into `logFile` under `.fixture/`
 * (read on a startup timeout so the failure names an actual cause instead
 * of just "didn't come up"), and returns its pid. */
function spawnLogged(
  logFile: string,
  command: string,
  args: string[],
  opts: { cwd: string; env: NodeJS.ProcessEnv },
): number {
  const out = fs.openSync(path.join(FIXTURE_DIR, logFile), "a");
  const child = spawn(command, args, { cwd: opts.cwd, env: opts.env, stdio: ["ignore", out, out] });
  child.on("exit", () => fs.closeSync(out));
  if (!child.pid) throw new Error(`failed to spawn ${command} ${args.join(" ")}`);
  return child.pid;
}

export default async function globalSetup(_config: FullConfig): Promise<void> {
  buildFixture();

  const mcpPort = await freePort();
  const frontendPort = await freePort();

  // Rewrite the `{FRONTEND_PORT}` placeholder a plugin's fixture extension
  // (`fixture_pro.py`) may leave in local.yaml for its own web deep links
  // when that plugin is installed — a no-op replace otherwise, since the
  // OSS builder never writes such a key. A plain text substitution is safe:
  // `local.yaml` is otherwise exactly what the fixture wrote, and the MCP
  // server (started below) re-reads this file fresh on every request
  // rather than caching it at startup.
  const localYamlPath = path.join(PROJECT_DIR, "local.yaml");
  fs.writeFileSync(
    localYamlPath,
    fs.readFileSync(localYamlPath, "utf8").replace("{FRONTEND_PORT}", String(frontendPort)),
  );

  // MCP server (HTTP transport), same invocation shape as
  // tests/test_e2e_views.py::_start_mcp — project path/port passed via env
  // rather than interpolated into the `-c` string, so a fixture path with a
  // quote or backslash in it can never break the one-liner.
  const py = path.join(REPO_ROOT, ".venv", "bin", "python");
  const mcpPid = spawnLogged(
    "mcp.log",
    py,
    [
      "-c",
      "import os; from src.mcp.server import mcp_server; " +
        "mcp_server(path=os.environ['E2E_PROJECT_DIR'], transport='http', " +
        "port=int(os.environ['E2E_MCP_PORT']), host='127.0.0.1')",
    ],
    {
      cwd: REPO_ROOT,
      env: { ...process.env, E2E_PROJECT_DIR: PROJECT_DIR, E2E_MCP_PORT: String(mcpPort) },
    },
  );

  let frontendPid: number;
  try {
    await waitForHttp(mcpPort, 15_000);

    // `next dev` (not a static export) — see tests/test_e2e_views.py's
    // module docstring for why: this app is a single-route SPA, so there is
    // no per-route compile cost `next dev` repeats, and it reflects the
    // current source tree with no separate build step.
    frontendPid = spawnLogged(
      "frontend.log",
      "npm",
      ["run", "dev", "--", "-p", String(frontendPort)],
      {
        cwd: path.join(REPO_ROOT, "packages", "frontend"),
        env: { ...process.env, SPEC_MCP_PORT: String(mcpPort) },
      },
    );
    await waitForHttp(frontendPort, 60_000);
  } catch (e) {
    // Surface the tail of whichever log exists — a bare "timed out" hides
    // the actual startup error (missing venv, port already bound, etc.).
    for (const log of ["mcp.log", "frontend.log"]) {
      const p = path.join(FIXTURE_DIR, log);
      if (fs.existsSync(p)) {
        const tail = fs.readFileSync(p, "utf8").split("\n").slice(-40).join("\n");
        console.error(`--- ${log} (tail) ---\n${tail}`);
      }
    }
    throw e;
  }

  fs.writeFileSync(
    PORTS_PATH,
    JSON.stringify(
      {
        mcpPort,
        frontendPort,
        baseUrl: `http://127.0.0.1:${frontendPort}/`,
        mcpPid,
        frontendPid,
        projectDir: PROJECT_DIR,
      },
      null,
      2,
    ),
  );
}
