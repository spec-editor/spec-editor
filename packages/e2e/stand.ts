import { spawn, spawnSync } from "node:child_process";
import fs from "node:fs";
import http from "node:http";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { killProcessGroup, trackServerPid } from "./processGroup";
import { sampleProcess, watchStand } from "./stand-watchdog.js";
import { FIXTURE_PROJECT_KEY, fixtureProjectDir, fixtureProjectHeaders } from "./fixture-project.js";
import { claimStandPorts } from "./stand-ports.js";

/**
 * @implements REQ-220
 *
 * One isolated stand per Playwright worker: a copy of the fixture project,
 * an MCP server and a frontend on ports derived from the worker index, and a
 * run folder `<E2E_RUN_DIR>/worker-<index>/` holding the project, the
 * SPEC_EDITOR_HOME and the server logs. Nothing here is shared between
 * workers, so no spec reads or writes another worker's project. The one
 * shared artefact is the read-only production frontend build `global-setup.ts`
 * makes once (`next start` of every worker serves that same `.next`).
 */

const here = path.dirname(fileURLToPath(import.meta.url));
export const REPO_ROOT = path.resolve(here, "..", "..");

export interface Stand {
  mcpPort: number;
  frontendPort: number;
  baseUrl: string;
  /** S13's SDK demo static server — only a plugin suite's stand has one. */
  sdkPort?: number;
  /** @implements REQ-225 -- native server PID for thread sampling. */
  mcpPid?: number;
  frontendPid?: number;
  projectDir: string;
  /** This worker's own run folder. */
  runDir: string;
  /** @implements REQ-237 -- this server's own log file; never reused by a restarted worker. */
  mcpLog?: string;
  frontendLog?: string;
  /** `X-Project-*` headers scoping every request to this worker's project. */
  headers: Record<string, string>;
  /** @implements REQ-226 -- set by the watchdog when it stopped this stand over a limit. */
  watchdogFailure?: () => string | null;
}

/**
 * @implements COM-609 -- under SPEC_EDITOR_PROFILE=oss the plugin directory is
 * absent: the servers get a path that does not exist, so the open core is
 * exercised with nothing installed alongside it.
 */
export function standPluginsPath(workerDir: string, env: NodeJS.ProcessEnv = process.env): string {
  return env.SPEC_EDITOR_PROFILE === "oss"
    ? path.join(workerDir, "no-plugins")
    : path.join(REPO_ROOT, "plugins");
}

let current: Stand | null = null;

/** Registered by the worker fixture (`stand-fixture.ts`) for `helpers.ts`'s `readPorts()`. */
export function setCurrentStand(stand: Stand | null): void {
  current = stand;
}

export function currentStand(): Stand {
  if (!current) {
    throw new Error("no stand for this worker — import `test` from console-guard.js and run through playwright.");
  }
  return current;
}

/** What a remote run hands over: the stand's own URLs, no PIDs. */
export interface RemotePorts {
  mcpPort: number;
  frontendPort: number;
  baseUrl: string;
  mcpUrl: string;
  remote: true;
}

/**
 * @implements REQ-122 -- a remote stand (host element `base_url` / `mcp_url`)
 * hands over its URLs as SPEC_E2E_BASE_URL / SPEC_E2E_MCP_URL; `null` when
 * they are not set and every worker starts its own local servers.
 */
export function remotePorts(env: NodeJS.ProcessEnv = process.env): RemotePorts | null {
  const remoteBase = env.SPEC_E2E_BASE_URL;
  const remoteMcp = env.SPEC_E2E_MCP_URL;
  if (!remoteBase || !remoteMcp) return null;
  return {
    mcpPort: Number(new URL(remoteMcp).port) || 0,
    frontendPort: Number(new URL(remoteBase).port) || 0,
    baseUrl: remoteBase,
    mcpUrl: remoteMcp,
    remote: true,
  };
}

function isAlive(pid: number): boolean {
  try {
    process.kill(pid, 0);
    return true;
  } catch {
    return false;
  }
}

/** Mirrors `tests/test_e2e_views.py::_wait_for_http` — poll until something
 * answers, rather than trusting a fixed boot delay. With `pid`, a server
 * that has already exited fails the wait at once instead of after the whole
 * budget. The child's own startup marker must arrive before probing HTTP:
 * an older run may still be answering on a port this child failed to bind. */
export function waitForHttp(port: number, timeoutMs: number, pid: number, ready: () => boolean): Promise<void> {
  const deadline = Date.now() + timeoutMs;
  return new Promise((resolve, reject) => {
    const attempt = () => {
      if (!isAlive(pid)) {
        reject(new Error(`the server on 127.0.0.1:${port} (pid ${pid}) exited before answering`));
        return;
      }
      if (!ready()) {
        retry();
        return;
      }
      const req = http.get({ host: "127.0.0.1", port, path: "/", timeout: 1500 }, (res) => {
        res.resume();
        if (isAlive(pid)) resolve();
        else retry();
      });
      req.on("error", retry);
      req.on("timeout", () => {
        req.destroy(new Error("stand readiness request timed out"));
      });
    };
    const retry = () => {
      if (!isAlive(pid)) {
        reject(new Error(`the server on 127.0.0.1:${port} (pid ${pid}) exited before answering`));
        return;
      }
      if (Date.now() > deadline) {
        reject(new Error(`nothing answered on 127.0.0.1:${port}/ within ${timeoutMs}ms`));
        return;
      }
      setTimeout(attempt, 300);
    };
    attempt();
  });
}

/** The repo's `.venv` interpreter; a checkout without one (e.g. a verification
 * copy of the tree, where `.venv` is git-ignored and not copied) uses
 * `python3` from PATH. */
export function pythonBin(): string {
  const venvPy = path.join(REPO_ROOT, ".venv", "bin", "python");
  return fs.existsSync(venvPy) ? venvPy : "python3";
}

/**
 * @implements REQ-439 -- the build's stdout and stderr go to a log file in the
 * worker directory, so it never depends on how much the script prints; a failure
 * quotes the tail of that log.
 */
export function buildFixture(
  workerDir: string,
  projectDir: string,
  perfElements: number,
  traceScore: boolean,
  ownModel: boolean,
  script: string = path.join(REPO_ROOT, "scripts", "e2e_fixture.py"),
): void {
  // @implements REQ-200 -- every local demo stand starts with a clean seed,
  // so a recorded edit cannot leak into the next recording.
  // @implements REQ-201 -- re-shoot the gallery from the same clean project.
  // A server from a previous run may still be writing into the tree while it
  // shuts down (ENOTEMPTY), so retry the removal instead of failing at once.
  fs.rmSync(workerDir, { recursive: true, force: true, maxRetries: 10, retryDelay: 200 });
  fs.mkdirSync(workerDir, { recursive: true });
  // @implements COM-1492 -- scripts/e2e_fixture.py seeds the minimal run-time data
  // (op events, a journal run) the event graph, coverage matrix and run interaction see.
  const logPath = path.join(workerDir, "fixture-build.log");
  const logFd = fs.openSync(logPath, "w");
  // @implements COM-669 @implements CON-071 -- the fixture builder loads the
  // same directory plugins as the MCP server below (this checkout's own
  // `plugins/`): an inherited SPEC_EDITOR_PLUGINS_PATH pointing at another
  // build revision imports a plugin this tree's core no longer matches.
  let result: ReturnType<typeof spawnSync>;
  try {
    // @implements REQ-239 -- a large --trace-score fixture output once failed with ENOBUFS;
    // with the output in a file there is no buffer to overflow.
    result = spawnSync(pythonBin(), [script, projectDir, "--perf-elements", String(perfElements), ...(traceScore ? ["--trace-score"] : [])], {
      cwd: REPO_ROOT,
      stdio: ["ignore", logFd, logFd],
      env: {
        ...process.env,
        SPEC_EDITOR_HOME: path.join(workerDir, "home"),
        SPEC_EDITOR_PLUGINS_PATH: standPluginsPath(workerDir),
        SPEC_EDITOR_E2E_OWN_MODEL: ownModel ? "1" : "",
      },
    });
  } finally {
    fs.closeSync(logFd);
  }
  if (result.error || result.status !== 0) {
    const size = fs.statSync(logPath).size;
    const keep = Math.min(size, 8192);
    const buf = Buffer.alloc(keep);
    const fd = fs.openSync(logPath, "r");
    try {
      fs.readSync(fd, buf, 0, keep, size - keep);
    } finally {
      fs.closeSync(fd);
    }
    throw new Error(
      `${path.basename(script)} failed (exit ${result.status}${result.error ? `, ${result.error.message}` : ""}); log ${logPath}, tail:\n${buf.toString("utf8")}`,
    );
  }
  if (ownModel) overlayOwnModel(projectDir);
}

/**
 * @implements REQ-284 @implements REQ-285 -- the release screencasts browse
 * spec-editor's own model: the worker's project gets a copy of this checkout's
 * `aspects/` and its checkout as the code repo the code panel reads, on top of
 * the fixture's valid project files. The checkout itself is never written.
 */
function overlayOwnModel(projectDir: string): void {
  const aspects = path.join(REPO_ROOT, "aspects");
  if (!fs.existsSync(aspects)) throw new Error(`own model not found: ${aspects}`);
  const projectAspects = path.join(projectDir, "aspects");
  const fixtureSources = path.join(projectAspects, "sources");
  const preservedFixtures = new Map<string, string>();
  if (fs.existsSync(fixtureSources)) {
    for (const name of fs.readdirSync(fixtureSources)) {
      if (!name.endsWith(".md")) continue;
      const rel = `sources/${name}`;
      preservedFixtures.set(rel, fs.readFileSync(path.join(fixtureSources, name), "utf8"));
    }
  }
  fs.rmSync(projectAspects, { recursive: true, force: true });
  fs.cpSync(aspects, projectAspects, { recursive: true });
  for (const [rel, content] of preservedFixtures) {
    const dest = path.join(projectAspects, rel);
    if (!fs.existsSync(dest)) {
      fs.mkdirSync(path.dirname(dest), { recursive: true });
      fs.writeFileSync(dest, content, "utf8");
    }
  }
  fs.copyFileSync(path.join(REPO_ROOT, "methodology.yaml"), path.join(projectDir, "methodology.yaml"));
  fs.writeFileSync(path.join(projectDir, "project.yaml"), "key: se\nname: spec-editor\n");
  const codeRepo = path.join(projectDir, ".code-repo");
  fs.rmSync(codeRepo, { recursive: true, force: true });
  fs.symlinkSync(REPO_ROOT, codeRepo, "dir");
}

/** Reserves a fresh log file `<name>-<n>.log` in `logDir` (created with the
 * exclusive flag, so no earlier server's log is ever opened for writing again). */
export function reserveLogFile(logDir: string, name: string): string {
  fs.mkdirSync(logDir, { recursive: true });
  for (let n = 1; ; n++) {
    const file = path.join(logDir, `${name}-${n}.log`);
    try {
      fs.closeSync(fs.openSync(file, "wx"));
      return file;
    } catch (e) {
      if ((e as NodeJS.ErrnoException).code !== "EEXIST") throw e;
    }
  }
}

export interface LoggedServer {
  pid: number;
  logFile: string;
  /** Resolves with the exit reason once the process has exited. */
  exited: Promise<string>;
  /** The exit reason, or null while the process is running. */
  exitReason: () => string | null;
}

/** @implements REQ-237 -- spawns `child` detached (its own process group, so
 * `killProcessGroup` can later kill it and anything it forks in one shot),
 * tees its stdout/stderr into its own new `<logName>-<n>.log` under `logDir`
 * (a restarted worker never truncates an earlier server's output; read on a
 * startup failure so the message names an actual cause), tracks the pid for the
 * abort handlers (@implements COM-527) right away and returns it. */
export function spawnLogged(
  logDir: string,
  logName: string,
  command: string,
  args: string[],
  opts: { cwd: string; env: NodeJS.ProcessEnv },
): LoggedServer {
  const logFile = reserveLogFile(logDir, logName);
  const out = fs.openSync(logFile, "a");
  const child = spawn(command, args, {
    cwd: opts.cwd,
    env: opts.env,
    stdio: ["ignore", out, out],
    detached: true,
  });
  child.unref();
  let reason: string | null = null;
  const exited = new Promise<string>((resolve) => {
    const done = (r: string) => {
      if (reason !== null) return;
      reason = r;
      fs.writeSync(out, `\n[stand] ${reason}\n`);
      fs.closeSync(out);
      resolve(reason);
    };
    child.on("exit", (code, signal) => done(signal ? `killed by ${signal}` : `exit code ${code}`));
    child.on("error", (err) => done(`spawn error: ${err.message}`));
  });
  if (!child.pid) throw new Error(`failed to spawn ${command} (log: ${logFile}; exit reason: spawn did not create a process)`);
  trackServerPid(child.pid);
  return { pid: child.pid, logFile, exited, exitReason: () => reason };
}

/**
 * @implements REQ-220 -- builds worker `workerIndex`'s fixture project copy in
 * its own run folder and starts its MCP server and frontend on ports derived
 * from the index. A remote stand (REQ-122) is shared by definition: nothing is
 * built or spawned, every worker gets its URLs.
 */
export async function startStand(workerIndex: number, perfElements = 0, traceScore = false, ownModel = false): Promise<{ stand: Stand; stop: () => Promise<void> }> {
  const runDir = process.env.E2E_RUN_DIR as string;
  const workerDir = path.join(runDir, `worker-${workerIndex}`);
  const projectDir = fixtureProjectDir(workerDir);
  const headers = fixtureProjectHeaders(projectDir);

  const remote = remotePorts();
  if (remote) {
    if (perfElements) throw new Error("The render-budget fixture requires its own local stand");
    if (traceScore) throw new Error("The trace-score fixture requires its own local stand");
    return { stand: { ...remote, projectDir, runDir: workerDir, headers }, stop: async () => {} };
  }

  // @implements COM-683 -- every worker builds its own fixture project; a
  // folder already on disk is never reused (it would carry a journal the
  // stand refuses: "Journal continuity violated").
  // @implements REQ-236 -- a restarted worker reuses its index: retry the start
  // (whatever made the server exit) before the worker's tests fail. Logs live
  // outside `workerDir`, which every attempt rebuilds from scratch.
  const logDir = path.join(runDir, `worker-${workerIndex}-logs`);
  let lastError: unknown;
  for (let attempt = 1; attempt <= STAND_START_ATTEMPTS; attempt++) {
    try {
      return await startLocalStand(workerIndex, workerDir, logDir, projectDir, headers, perfElements, traceScore, ownModel);
    } catch (e) {
      if (e instanceof WatchdogStop) throw e;
      lastError = e;
      console.error(`worker-${workerIndex}: stand start attempt ${attempt}/${STAND_START_ATTEMPTS} failed: ${(e as Error).message}`);
    }
  }
  throw lastError;
}

const STAND_START_ATTEMPTS = 3;

class WatchdogStop extends Error {}

async function startLocalStand(
  workerIndex: number,
  workerDir: string,
  logDir: string,
  projectDir: string,
  headers: Record<string, string>,
  perfElements: number,
  traceScore: boolean,
  ownModel: boolean,
): Promise<{ stand: Stand; stop: () => Promise<void> }> {
  buildFixture(workerDir, projectDir, perfElements, traceScore, ownModel);
  // @implements REQ-236 -- wait for the predecessor to release its ports, else take free ones.
  const { mcpPort, frontendPort } = await claimStandPorts(workerIndex);

  // Rewrite the `{FRONTEND_PORT}` placeholder a plugin's fixture extension
  // (`fixture_pro.py`) may leave in local.yaml for its own web deep links —
  // a no-op replace otherwise.
  const localYamlPath = path.join(projectDir, "local.yaml");
  fs.writeFileSync(
    localYamlPath,
    fs.readFileSync(localYamlPath, "utf8").replace("{FRONTEND_PORT}", String(frontendPort)),
  );

  let frontend: LoggedServer | undefined;
  let frontendPid: number | undefined;
  let mcp: LoggedServer | undefined;
  let mcpPid: number | undefined;
  let failure: string | null = null;
  let started = false;
  let stopWatch = () => {};
  const samplesPath = path.join(workerDir, "stand-threads.csv");
  fs.writeFileSync(samplesPath, "timestamp_ms,pid,threads,cpu_percent\n");
  try {
    // @implements REQ-239 -- Next owns its port before MCP plugin startup.
    // A temporary listener released before `next start` left a bind race,
    // especially with outgoing connections using the ephemeral port range.
    frontend = spawnLogged(
      logDir,
      "frontend",
      "npm",
      ["run", "start", "--", "-H", "127.0.0.1", "-p", String(frontendPort)],
      { cwd: path.join(REPO_ROOT, "packages", "frontend"), env: { ...process.env, SPEC_MCP_PORT: String(mcpPort) } },
    );
    frontendPid = frontend.pid;
    const frontendLog = frontend.logFile;
    await waitForHttp(frontendPort, 60_000, frontendPid, () =>
      fs.readFileSync(frontendLog, "utf8").includes("Ready in"),
    );

    // MCP server (HTTP transport), same invocation shape as
    // tests/test_e2e_views.py::_start_mcp — project path/port passed via env
    // rather than interpolated into the `-c` string.
    // Directory plugins come from this checkout's own `plugins/` (@implements COM-669)
    // @implements COM-1509 -- plus the fixture plugin that ships a .wasm asset
    // (fixtures/wasm-plugin), registered in-process for @plugin-wasm-asset.
    mcp = spawnLogged(
      logDir,
      "mcp",
      pythonBin(),
      [
        // @implements REQ-227 -- flush stdout/stderr to mcp.log even if the watchdog stops the server.
        "-u",
        "-c",
        "import os, importlib.util as u\n" +
          // @implements COM-609 -- the oss profile registers no plugin, not even the fixture one.
          "if os.environ.get('SPEC_EDITOR_PROFILE') != 'oss':\n" +
          "  s = u.spec_from_file_location('e2e_wasm_plugin', os.environ['E2E_WASM_PLUGIN']); " +
          "m = u.module_from_spec(s); s.loader.exec_module(m); m.register()\n" +
          // @implements REQ-099 -- the record names this stand's frontend as the
          // project's web UI, so COM-2251's origin check answers its browser calls.
          "from src.config.project_registry import record_project_port, registry_home; " +
          "record_project_port(registry_home(), os.environ['E2E_PROJECT_KEY'], 'ui', int(os.environ['E2E_UI_PORT']))\n" +
          "from src.mcp.server import mcp_server; " +
          "mcp_server(path=os.environ['E2E_PROJECT_DIR'], transport='http', " +
          "port=int(os.environ['E2E_MCP_PORT']), host='127.0.0.1', key=os.environ['E2E_PROJECT_KEY'])",
      ],
      {
        cwd: REPO_ROOT,
        env: {
          ...process.env,
          SPEC_EDITOR_HOME: path.join(workerDir, "home"),
          // @implements REQ-220 -- the stand's control-loop.json stays in its own
          // run folder; in ~/.spec-editor it trips the REQ-223 pytest guard (COM-1854#AC-1).
          SPEC_EDITOR_LOOP_STATE_DIR: path.join(workerDir, "loops"),
          SPEC_EDITOR_PLUGINS_PATH: standPluginsPath(workerDir),
          E2E_PROJECT_DIR: projectDir,
          E2E_PROJECT_KEY: FIXTURE_PROJECT_KEY,
          E2E_MCP_PORT: String(mcpPort),
          E2E_UI_PORT: String(frontendPort),
          // @implements REQ-227 -- the server's root logger is ERROR-only by
          // default, which leaves mcp.log empty; the stand asks for INFO.
          SPEC_EDITOR_LOG_LEVEL: "INFO",
          E2E_WASM_PLUGIN: path.join(REPO_ROOT, "packages", "e2e", "fixtures", "wasm-plugin", "plugin.py"),
        },
      },
    );

    mcpPid = mcp.pid;
    // @implements REQ-225 @implements REQ-226 -- watch plugin startup as well as
    // the tests; every row identifies the actual native process being measured.
    stopWatch = watchStand(`worker-${workerIndex} (mcp pid ${mcpPid})`, mcpPid, (message, reason) => {
      // @implements REQ-236 -- readiness owns early exits and retries them.
      // A confirmed exit is distinct from a limit breach or denied sampling,
      // which must still fail the run under REQ-225/REQ-226.
      if (!started && reason === "exit") return;
      failure = message;
      console.error(message);
      void stopStand({ mcpPid, frontendPid });
    }, undefined, (pid) => sampleProcess(pid, pythonBin()), (s) => {
      fs.appendFileSync(samplesPath, `${Date.now()},${mcpPid},${s.threads},${s.cpu}\n`);
    });
    if (failure) throw new Error(failure);
    // @implements WID-046 -- a cold server on a busy machine needs the
    // generous budget; a crashed server still fails at once.
    const mcpLog = mcp.logFile;
    await Promise.race([
      waitForHttp(mcpPort, 60_000, mcpPid, () =>
        fs.readFileSync(mcpLog, "utf8").includes(
          `MCP HTTP server listening on http://127.0.0.1:${mcpPort}/mcp`,
        ),
      ),
      frontend.exited.then((reason) => { throw new Error(`frontend exited during MCP startup: ${reason}`); }),
    ]);
    if (failure) throw new Error(failure);
    // Either child may have exited while the other was becoming ready.
    // During startup the watchdog leaves exits to this retry path.
    for (const server of [mcp, frontend]) {
      if (server.exitReason() !== null || !isAlive(server.pid)) {
        throw new Error(`server pid ${server.pid} exited before the stand was ready`);
      }
    }
    started = true;
  } catch (e) {
    stopWatch();
    // Identify the failed child before cleanup kills its healthy sibling.
    // Otherwise an exited frontend can be reported as an MCP SIGTERM.
    const dead = [mcp, frontend].find((server) => server &&
      (server.exitReason() !== null || !isAlive(server.pid)));
    const culprit = dead ?? (mcp ?? frontend);
    if (!culprit) throw e;
    const reason = culprit.exitReason() ?? (!isAlive(culprit.pid) ? await culprit.exited : "still running");
    await stopStand({ mcpPid, frontendPid });
    // @implements WID-012 @implements REQ-237 -- surface the tail of whichever log exists.
    for (const server of [mcp, frontend]) {
      if (server && fs.existsSync(server.logFile)) {
        const tail = fs.readFileSync(server.logFile, "utf8").split("\n").slice(-40).join("\n");
        console.error(`--- ${server.logFile} (tail) ---\n${tail}`);
      }
    }
    const message = `${(e as Error).message} (log: ${culprit.logFile}; exit reason: ${reason})`;
    if (failure) throw new WatchdogStop(message);
    throw new Error(message);
  }

  const stand: Stand = {
    mcpPort,
    frontendPort,
    baseUrl: `http://127.0.0.1:${frontendPort}/`,
    mcpPid,
    frontendPid,
    projectDir,
    runDir: workerDir,
    mcpLog: mcp.logFile,
    frontendLog: frontend.logFile,
    headers,
  };
  stand.watchdogFailure = () => failure;
  return {
    stand,
    stop: async () => {
      stopWatch();
      await stopStand(stand);
      if (failure) throw new Error(failure);
    },
  };
}

/** Kills the worker's server process groups (a remote stand has none). */
export async function stopStand(stand: Pick<Stand, "mcpPid" | "frontendPid">): Promise<void> {
  await Promise.all(
    [stand.frontendPid, stand.mcpPid].filter((pid): pid is number => !!pid).map((pid) => killProcessGroup(pid)),
  );
}
