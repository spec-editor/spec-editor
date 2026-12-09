import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, expect, it } from "vitest";
import { spawnLogged } from "./stand.js";

let logDir: string;

afterEach(() => {
  if (logDir) fs.rmSync(logDir, { recursive: true, force: true });
});

/** @implements REQ-237 — an exiting server leaves its output; a restart keeps it. */
it("stand exit log keeps each exited server's output across a second start", async () => {
  logDir = fs.mkdtempSync(path.join(os.tmpdir(), "stand-log-"));
  const start = (text: string, code: number) =>
    spawnLogged(logDir, "mcp", process.execPath, ["-e", `
      console.log(${JSON.stringify(text)});
      console.error(${JSON.stringify(`${text} stderr`)});
      process.exitCode = ${code};
    `], {
      cwd: logDir,
      env: process.env,
    });
  const first = start("first server output", 3);
  expect(await first.exited).toBe("exit code 3");
  const firstOutput = fs.readFileSync(first.logFile, "utf8");
  expect(firstOutput).toContain("first server output\n");
  expect(firstOutput).toContain("first server output stderr\n");
  expect(firstOutput).toContain("[stand] exit code 3");
  const second = start("second server output", 4);
  expect(await second.exited).toBe("exit code 4");

  expect(second.logFile).not.toBe(first.logFile);
  for (const server of [first, second]) {
    expect(path.dirname(server.logFile)).toBe(logDir);
  }
  expect(fs.readFileSync(first.logFile, "utf8")).toBe(firstOutput);
  const secondOutput = fs.readFileSync(second.logFile, "utf8");
  expect(secondOutput).toContain("second server output\n");
  expect(secondOutput).toContain("second server output stderr\n");
  expect(secondOutput).toContain("[stand] exit code 4");
});
