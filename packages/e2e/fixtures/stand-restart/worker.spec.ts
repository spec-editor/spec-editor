import { spawn } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { expect } from "@playwright/test";
import { test as guardedTest } from "../../tests/console-guard.js";
import { openView } from "../../tests/helpers.js";
import { setCurrentStand, startStand, type Stand } from "../../stand.js";

const runDir = process.env.E2E_RUN_DIR!;
const observations = path.join(runDir, "workers.jsonl");

async function holdPredecessorPorts(stand: Stand): Promise<void> {
  const out = fs.openSync(path.join(runDir, "predecessor-ports.log"), "a");
  const child = spawn(process.execPath, ["-e", `
    const net = require('node:net');
    const ports = JSON.parse(process.argv[1]);
    Promise.all(ports.map(port => new Promise((resolve, reject) => {
      const server = net.createServer();
      server.once('error', reject);
      server.listen(port, '127.0.0.1', resolve);
    }))).then(() => process.send('holding'), error => {
      console.error(error); process.exit(1);
    });
    setTimeout(() => process.exit(0), 120_000).unref();
  `, JSON.stringify([stand.mcpPort, stand.frontendPort])], {
    detached: true,
    stdio: ["ignore", "ignore", out, "ipc"],
  });
  fs.closeSync(out);
  fs.writeFileSync(path.join(runDir, "predecessor-pid"), String(child.pid));
  await new Promise<void>((resolve, reject) => {
    child.once("message", () => resolve());
    child.once("error", reject);
    child.once("exit", (code, signal) => reject(new Error(`port holder exited: ${signal ?? code}`)));
  });
  // The holder represents a predecessor still shutting down. It must outlive
  // this worker; the enclosing test owns its cleanup, with a timer as a bound.
  child.disconnect();
  child.unref();
}

const test = guardedTest.extend({
  stand: async ({}, use, workerInfo) => {
    const first = !fs.existsSync(observations);
    const running = await startStand(workerInfo.parallelIndex);
    setCurrentStand(running.stand);
    fs.appendFileSync(observations, JSON.stringify({
      pid: process.pid,
      index: workerInfo.parallelIndex,
      workerIndex: workerInfo.workerIndex,
      mcpPort: running.stand.mcpPort,
      frontendPort: running.stand.frontendPort,
      mcpLog: running.stand.mcpLog,
      frontendLog: running.stand.frontendLog,
    }) + "\n");
    try {
      await use(running.stand);
    } finally {
      setCurrentStand(null);
      await running.stop();
      if (first) await holdPredecessorPorts(running.stand);
    }
  },
});

test("predecessor fails intentionally", async () => {
  expect(true, "intentional predecessor failure").toBe(false);
});

test("successor serves the production UI", async ({ page }) => {
  await openView(page, "inbox");
});
