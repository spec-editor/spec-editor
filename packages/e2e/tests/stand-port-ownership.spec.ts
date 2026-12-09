import fs from "node:fs";
import net from "node:net";
import path from "node:path";
import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { allocateStandPortBase } from "../stand-ports.js";
import { startStand } from "../stand.js";

/** @implements REQ-239 -- exercise real Next/MCP processes under port contention. */
test("the production frontend owns its port throughout MCP startup @stand-port-ownership", async ({ stand, request }, testInfo) => {
  test.skip(!stand.mcpPid, "requires a local stand");
  test.setTimeout(240_000);
  const runDir = path.join(stand.runDir, "port-ownership");
  fs.mkdirSync(runDir, { recursive: true });
  const entered = path.join(runDir, "mcp-entered");
  const release = path.join(runDir, "mcp-release");
  // Python loads sitecustomize before the MCP command. Pause that process
  // before it can report readiness, without replacing either real server.
  fs.writeFileSync(path.join(runDir, "sitecustomize.py"), `
import os, pathlib, time
if os.environ.get("E2E_MCP_PORT"):
    pathlib.Path(${JSON.stringify(entered)}).write_text(os.environ["E2E_MCP_PORT"])
    deadline = time.monotonic() + 90
    while not pathlib.Path(${JSON.stringify(release)}).exists():
        if time.monotonic() >= deadline:
            os._exit(88)
        time.sleep(0.05)
`);
  const base = await allocateStandPortBase(1);
  const previous = {
    E2E_RUN_DIR: process.env.E2E_RUN_DIR,
    E2E_PORT_BASE: process.env.E2E_PORT_BASE,
    PYTHONPATH: process.env.PYTHONPATH,
  };
  process.env.E2E_RUN_DIR = runDir;
  process.env.E2E_PORT_BASE = String(base);
  process.env.PYTHONPATH = [runDir, previous.PYTHONPATH].filter(Boolean).join(path.delimiter);
  const starting = startStand(0).then(
    (running) => ({ running, error: null }),
    (error: unknown) => ({ running: null, error }),
  );
  try {
    await expect.poll(() => fs.existsSync(entered) ? fs.readFileSync(entered, "utf8") : "", { timeout: 30_000 }).toMatch(/^\d+$/);
    const frontendPort = Number(fs.readFileSync(entered, "utf8")) + 1;
    const competitor = net.createServer();
    try {
      const binding = new Promise<void>((resolve, reject) => {
        competitor.once("error", reject);
        competitor.listen(frontendPort, "127.0.0.1", resolve);
      });
      await expect(binding).rejects.toMatchObject({ code: "EADDRINUSE" });
    } finally {
      if (competitor.listening) await new Promise<void>((resolve) => competitor.close(() => resolve()));
    }
    // A dummy reservation also rejects a competing bind. Require the actual
    // production page while MCP is still paused to rule out a handoff race.
    const response = await request.get(`http://127.0.0.1:${frontendPort}/`, { timeout: 5_000 });
    expect(response.status()).toBe(200);
    expect(await response.text()).toContain("/_next/static/");
    fs.writeFileSync(release, "");
    const result = await starting;
    if (result.error) throw result.error;
    expect(result.running!.stand.frontendPort).toBe(frontendPort);
    expect(fs.readFileSync(result.running!.stand.frontendLog!, "utf8")).not.toContain("EADDRINUSE");
  } finally {
    fs.writeFileSync(release, "");
    try {
      const result = await starting;
      if (result.running) {
        await result.running.stop();
        for (const [name, log] of [["mcp", result.running.stand.mcpLog], ["frontend", result.running.stand.frontendLog]]) {
          await testInfo.attach(`port-ownership-${name}`, { path: log!, contentType: "text/plain" });
        }
      }
    } finally {
      for (const [key, value] of Object.entries(previous)) {
        if (value === undefined) delete process.env[key];
        else process.env[key] = value;
      }
    }
  }
});
