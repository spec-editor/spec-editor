import fs from "node:fs";
import path from "node:path";
import { expect } from "@playwright/test";
import { test } from "./console-guard.js";

/**
 * @implements REQ-227
 * The worker keeps actual MCP server output in mcp.log for diagnosis after
 * the run. Check the server's INFO entry so an unrelated warning cannot pass.
 */
test("stand server writes a non-empty mcp.log @stand-log", async ({ stand }, testInfo) => {
  const logPath = stand.mcpLog!;
  await expect.poll(() => (fs.existsSync(logPath) ? fs.readFileSync(logPath, "utf8") : ""), {
    message: `MCP server log at ${logPath} must contain its project startup entry`,
    timeout: 15_000,
    intervals: [500],
  }).toContain("mcp_project_loaded");
  expect(fs.statSync(logPath).size).toBeGreaterThan(0);
  expect(fs.readFileSync(logPath, "utf8")).toContain(stand.projectDir);
  await testInfo.attach("mcp.log", { path: logPath, contentType: "text/plain" });
});
