import { EventEmitter } from "node:events";
import { spawn, spawnSync } from "node:child_process";
import fs from "node:fs";
import http from "node:http";
import os from "node:os";
import path from "node:path";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { killProcessGroup } from "./processGroup";
import { watchStand } from "./stand-watchdog.js";
import { startStand } from "./stand.js";
import { claimStandPorts } from "./stand-ports.js";

vi.mock("node:child_process", () => ({ spawn: vi.fn(), spawnSync: vi.fn() }));
vi.mock("./processGroup", () => ({ killProcessGroup: vi.fn(), trackServerPid: vi.fn() }));
vi.mock("./stand-ports.js", () => ({
  claimStandPorts: vi.fn(async () => ({ mcpPort: 53000, frontendPort: 53001 })),
}));
vi.mock("./stand-watchdog.js", () => ({ sampleProcess: vi.fn(), watchStand: vi.fn() }));

let runDir: string;
let crash: "mcp" | "frontend";
let failures: number;
let starts: Record<string, number>;
let alive: Set<number>;
let children: Map<number, EventEmitter>;
let watchers: Map<number, (message: string, reason?: "exit") => void>;
let startupError: string | undefined;

beforeEach(() => {
  vi.useFakeTimers();
  runDir = fs.mkdtempSync(path.join(os.tmpdir(), "stand-start-"));
  vi.stubEnv("E2E_RUN_DIR", runDir);
  vi.stubEnv("SPEC_E2E_BASE_URL", "");
  vi.stubEnv("SPEC_E2E_MCP_URL", "");
  crash = "mcp";
  failures = 1;
  starts = { mcp: 0, frontend: 0 };
  alive = new Set();
  children = new Map();
  watchers = new Map();
  startupError = undefined;
  vi.spyOn(console, "error").mockImplementation(() => {});
  vi.spyOn(process, "kill").mockImplementation((pid) => {
    if (!alive.has(Number(pid))) throw Object.assign(new Error("exited"), { code: "ESRCH" });
    return true;
  });
  vi.mocked(spawnSync).mockImplementation(((_command: string, args: string[]) => {
    const projectDir = args[1];
    fs.mkdirSync(projectDir, { recursive: true });
    fs.writeFileSync(path.join(projectDir, "local.yaml"), "port: {FRONTEND_PORT}\n");
    return { status: 0 };
  }) as typeof spawnSync);
  vi.mocked(watchStand).mockImplementation((_name, pid, onBreach) => {
    watchers.set(pid, onBreach);
    return () => watchers.delete(pid);
  });
  vi.mocked(spawn).mockImplementation(((_command: string, _args: string[], opts: { env: NodeJS.ProcessEnv; stdio: number[] }) => {
    const name = opts.env.E2E_MCP_PORT ? "mcp" : "frontend";
    starts[name]++;
    const pid = 100 + children.size;
    const child = Object.assign(new EventEmitter(), { pid, unref: vi.fn() });
    children.set(pid, child);
    alive.add(pid);
    if (name === crash && starts[name] <= failures) {
      queueMicrotask(() => {
        fs.writeSync(opts.stdio[1], startupError ?? `${name} startup failed for an arbitrary reason\n`);
        alive.delete(pid);
        child.emit("exit", 23, null);
        watchers.get(pid)?.(`process ${pid} exited`, "exit");
      });
    } else {
      fs.writeSync(opts.stdio[1], name === "mcp"
        ? `MCP HTTP server listening on http://127.0.0.1:${opts.env.E2E_MCP_PORT}/mcp\n`
        : "Ready in 100ms\n");
    }
    return child;
  }) as unknown as typeof spawn);
  vi.mocked(killProcessGroup).mockImplementation(async (pid) => {
    if (alive.delete(pid)) children.get(pid)?.emit("exit", null, "SIGTERM");
  });
  vi.spyOn(http, "get").mockImplementation(((_opts: unknown, respond: (res: unknown) => void) => {
    queueMicrotask(() => respond({ resume: vi.fn() }));
    return new EventEmitter();
  }) as typeof http.get);
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.resetAllMocks();
  vi.unstubAllEnvs();
  vi.useRealTimers();
  fs.rmSync(runDir, { recursive: true, force: true });
});

/** @implements REQ-236 @implements REQ-237 */
it.each([
  { server: "mcp", earlyExits: 1 },
  { server: "frontend", earlyExits: 1 },
  { server: "mcp", earlyExits: 2 },
  { server: "frontend", earlyExits: 2 },
] as const)("recovers after $earlyExits early $server exits and keeps every attempt's log", async ({ server, earlyExits }) => {
  crash = server;
  failures = earlyExits;
  const starting = startStand(0);
  await vi.runAllTimersAsync();
  const running = await starting;
  try {
    expect(starts[server]).toBe(earlyExits + 1);
    // A bind race can invalidate the ports after probing: every new attempt
    // must wait for or replace the ports again rather than reuse that pair.
    expect(claimStandPorts).toHaveBeenCalledTimes(earlyExits + 1);
    const logs = path.join(runDir, "worker-0-logs");
    for (let attempt = 1; attempt <= earlyExits; attempt++) {
      const output = fs.readFileSync(path.join(logs, `${server}-${attempt}.log`), "utf8");
      expect(output).toContain("startup failed for an arbitrary reason");
      expect(output).toContain("exit code 23");
    }
    expect(fs.existsSync(path.join(logs, `${server}-${earlyExits + 1}.log`))).toBe(true);
  } finally {
    await running.stop();
  }
  expect(alive.size).toBe(0);
});

/** @implements REQ-236 */
it("retries when the frontend exits while the MCP is becoming ready", async () => {
  failures = 0;
  let exited = false;
  vi.mocked(http.get).mockImplementation(((opts: { port: number }, respond: (res: unknown) => void) => {
    queueMicrotask(() => {
      if (opts.port === 53000 && !exited) {
        exited = true;
        alive.delete(100);
        children.get(100)!.emit("exit", null, "SIGTERM");
      }
      respond({ resume: vi.fn() });
    });
    return new EventEmitter();
  }) as typeof http.get);

  const starting = startStand(0);
  await vi.runAllTimersAsync();
  const running = await starting;
  try {
    expect(starts.mcp).toBe(2);
    expect(alive.has(running.stand.mcpPid!)).toBe(true);
    expect(alive.has(running.stand.frontendPid!)).toBe(true);
    expect(fs.readFileSync(path.join(runDir, "worker-0-logs", "frontend-1.log"), "utf8")).toContain("killed by SIGTERM");
  } finally {
    await running.stop();
  }
  expect(alive.size).toBe(0);
});

/** @implements REQ-237 */
it.each(["mcp", "frontend"] as const)("reports the exited %s's own log and exit reason after exhausting retries", async (server) => {
  crash = server;
  failures = 3;
  const starting = startStand(0);
  const logFile = path.join(runDir, "worker-0-logs", `${server}-3.log`);
  const failed = expect(starting).rejects.toThrow(`log: ${logFile}; exit reason: exit code 23`);
  await vi.runAllTimersAsync();
  await failed;
  expect(starts[server]).toBe(3);
  expect(fs.readFileSync(logFile, "utf8")).toContain(`${server} startup failed for an arbitrary reason`);
  expect(alive.size).toBe(0);
});

/** @implements REQ-237 */
it("keeps predecessor logs when the same worker index starts again and retries", async () => {
  failures = 0;
  const firstStarting = startStand(0);
  await vi.runAllTimersAsync();
  const first = await firstStarting;
  await first.stop();
  const previousLogs = [first.stand.mcpLog!, first.stand.frontendLog!].map((file) => ({
    file,
    output: fs.readFileSync(file, "utf8"),
  }));

  failures = 2; // The replacement's first MCP exits; its next attempt succeeds.
  const secondStarting = startStand(0);
  await vi.runAllTimersAsync();
  const second = await secondStarting;
  try {
    expect(starts.mcp).toBe(3);
    expect(second.stand.mcpLog).not.toBe(first.stand.mcpLog);
    expect(second.stand.frontendLog).not.toBe(first.stand.frontendLog);
    for (const { file, output } of previousLogs) {
      expect(output).not.toBe("");
      expect(fs.readFileSync(file, "utf8")).toBe(output);
    }
    expect(fs.readFileSync(path.join(runDir, "worker-0-logs", "mcp-2.log"), "utf8"))
      .toContain("exit code 23");
  } finally {
    await second.stop();
  }
  expect(alive.size).toBe(0);
});

/** @implements REQ-239 */
it("starts MCP only after its own frontend is serving HTTP", async () => {
  failures = 0;
  const launch = vi.mocked(spawn).getMockImplementation()!;
  vi.mocked(spawn).mockImplementation(((command, args, opts) => {
    if (opts?.env?.E2E_MCP_PORT) {
      expect(http.get).toHaveBeenCalledWith(
        expect.objectContaining({ port: 53001 }), expect.any(Function),
      );
    }
    return launch(command, args ?? [], opts ?? {});
  }) as typeof spawn);
  const running = await startStand(0);
  await running.stop();
  expect(alive.size).toBe(0);
});

/** @implements REQ-239 */
it("does not boot MCP when the frontend cannot bind on any attempt", async () => {
  crash = "frontend";
  failures = 3;
  startupError = "Error: listen EADDRINUSE: address already in use 127.0.0.1:53001\n";
  const starting = startStand(0);
  const failed = expect(starting).rejects.toThrow("exit code 23");
  await vi.runAllTimersAsync();
  await failed;
  expect(starts).toEqual({ mcp: 0, frontend: 3 });
  expect(alive.size).toBe(0);
});

/** @implements REQ-239 @implements REQ-236 */
it("reclaims ports after EADDRINUSE before booting MCP and propagates the new pair", async () => {
  crash = "frontend";
  failures = 1;
  startupError = "Error: listen EADDRINUSE: address already in use 127.0.0.1:53001\n";
  vi.mocked(claimStandPorts)
    .mockResolvedValueOnce({ mcpPort: 53000, frontendPort: 53001 })
    .mockResolvedValueOnce({ mcpPort: 54000, frontendPort: 54001 });
  const starting = startStand(0);
  await vi.runAllTimersAsync();
  const running = await starting;
  try {
    expect(starts).toEqual({ mcp: 1, frontend: 2 });
    expect(running.stand).toMatchObject({ mcpPort: 54000, frontendPort: 54001, baseUrl: "http://127.0.0.1:54001/" });
    expect(fs.readFileSync(path.join(running.stand.projectDir, "local.yaml"), "utf8")).toContain("54001");
    expect(vi.mocked(spawn).mock.calls[1][1]).toContain("54001");
    expect(vi.mocked(spawn).mock.calls[1][2]?.env?.SPEC_MCP_PORT).toBe("54000");
    expect(vi.mocked(spawn).mock.calls[2][2]?.env?.E2E_MCP_PORT).toBe("54000");
    expect(fs.readFileSync(path.join(runDir, "worker-0-logs", "frontend-1.log"), "utf8")).toContain("EADDRINUSE");
  } finally {
    await running.stop();
  }
  expect(alive.size).toBe(0);
});

/** @implements REQ-226 */
it("does not hide a watchdog limit breach behind a successful retry", async () => {
  failures = 0;
  vi.mocked(watchStand).mockImplementation((_name, _pid, onBreach) => {
    onBreach("worker-0 reached the thread limit: 300 threads measured, must stay below 300");
    return vi.fn();
  });
  await expect(startStand(0)).rejects.toThrow("must stay below 300");
  expect(starts.mcp).toBe(1);
  expect(alive.size).toBe(0);
});

it("prepares the requested render-budget dataset before starting the stand", async () => {
  failures = 0;
  const running = await startStand(0, 1200);
  try {
    expect(vi.mocked(spawnSync).mock.calls[0][1]).toEqual([
      expect.stringContaining("e2e_fixture.py"), running.stand.projectDir, "--perf-elements", "1200",
    ]);
  } finally {
    await running.stop();
  }
});
