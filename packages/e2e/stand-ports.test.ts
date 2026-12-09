import net from "node:net";
import { afterEach, expect, it, vi } from "vitest";
import { allocateStandPortBase, claimStandPorts, standPorts } from "./stand-ports.js";

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
  vi.unstubAllEnvs();
});

/** @implements REQ-236 */
it("waits for an exiting predecessor to release the preferred ports", async () => {
  vi.useFakeTimers();
  vi.stubEnv("E2E_PORT_BASE", "53000");
  const busy = [53000, 53001];
  const os = ports([], busy);
  const claiming = claimStandPorts(0, 1000);
  await vi.advanceTimersByTimeAsync(250);
  busy.length = 0;
  await vi.advanceTimersByTimeAsync(250);
  await expect(claiming).resolves.toEqual({ mcpPort: 53000, frontendPort: 53001 });
  expect(os.held.size).toBe(0);
});

/** @implements REQ-236 */
it("chooses distinct free ports when the predecessor keeps its ports", async () => {
  vi.stubEnv("E2E_PORT_BASE", "53000");
  const os = ports([54000], [53000, 53001]);
  await expect(claimStandPorts(0, 0)).resolves.toEqual({ mcpPort: 54000, frontendPort: 54001 });
  expect(os.attempted).toEqual([53000, 54000, 54001]);
  expect(os.held.size).toBe(0);
});

/** Model OS port ownership without opening sockets in a restricted runner. */
function ports(candidates: number[], busy: number[] = []) {
  const held = new Set<number>();
  const attempted: number[] = [];
  vi.spyOn(net, "createServer").mockImplementation(() => {
    const server = new net.Server();
    let port: number;
    vi.spyOn(server, "listen").mockImplementation(((requested: number, _host: string, ready: () => void) => {
      port = requested || candidates.shift()!;
      attempted.push(port);
      queueMicrotask(() => {
        if (held.has(port) || busy.includes(port)) {
          server.emit("error", Object.assign(new Error(`port ${port} is busy`), { code: "EADDRINUSE" }));
        } else {
          held.add(port);
          ready();
        }
      });
      return server;
    }) as typeof server.listen);
    vi.spyOn(server, "address").mockImplementation(() => ({ address: "127.0.0.1", family: "IPv4", port }));
    vi.spyOn(server, "close").mockImplementation(((closed: () => void) => {
      held.delete(port);
      closed();
      return server;
    }) as typeof server.close);
    return server;
  });
  return { held, attempted };
}

/** @implements REQ-200 @implements REQ-220 */
it("retries the entire range when another run owns a worker's port and releases all probes", async () => {
  const os = ports([50000, 51000], [50003]);
  const base = await allocateStandPortBase(3);
  expect(base).toBe(51000);
  expect(os.attempted).toEqual([50000, 50001, 50002, 50003, 51000, 51001, 51002, 51003, 51004, 51005]);
  expect(os.held.size).toBe(0);
  vi.stubEnv("E2E_PORT_BASE", String(base));
  expect(standPorts(0)).toEqual({ mcpPort: 51000, frontendPort: 51001 });
  expect(standPorts(2)).toEqual({ mcpPort: 51004, frontendPort: 51005 });
});

it("honours an explicit base and refuses it when another stand is listening", async () => {
  const os = ports([], [24001]);
  await expect(allocateStandPortBase(1, 24000)).rejects.toMatchObject({ code: "EADDRINUSE" });
  expect(os.attempted).toEqual([24000, 24001]);
  expect(os.held.size).toBe(0);
});

it("tries another ephemeral base when the worker range would exceed TCP's port limit", async () => {
  const os = ports([65535, 52000]);
  expect(await allocateStandPortBase(2)).toBe(52000);
  expect(os.attempted).toEqual([65535, 52000, 52001, 52002, 52003]);
  expect(os.held.size).toBe(0);
});

it("reads the run's base after global setup instead of capturing a shared default at import", () => {
  vi.stubEnv("E2E_PORT_BASE", undefined);
  expect(() => standPorts(0)).toThrow("valid run port range");
  vi.stubEnv("E2E_PORT_BASE", "53000");
  expect(standPorts(1)).toEqual({ mcpPort: 53002, frontendPort: 53003 });
});

