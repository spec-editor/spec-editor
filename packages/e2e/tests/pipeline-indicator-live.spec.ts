import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { mcpHeaders } from "./helpers.js";

/** Opt-in check against a real running project; no MCP responses are mocked. */
test("live delivery page agrees with its engine heartbeat @pipeline-indicator-live", async ({ page }) => {
  const url = process.env.SPEC_EDITOR_LIVE_UI_URL;
  test.skip(!url, "Set SPEC_EDITOR_LIVE_UI_URL to check a running installation");
  await page.goto(url!);
  const mcpPort = await page.evaluate(() =>
    (window as unknown as { __SPEC_EDITOR_MCP_PORT__: number }).__SPEC_EDITOR_MCP_PORT__);
  const response = await page.request.post(`http://127.0.0.1:${mcpPort}/mcp`, {
    headers: mcpHeaders(),
    data: { jsonrpc: "2.0", id: 1, method: "tools/call", params: {
      name: "pipeline_status", arguments: {},
    } },
  });
  expect(response.ok()).toBeTruthy();
  const answer = await response.json();
  const status = JSON.parse(answer.result.content[0].text);
  expect(status.engine_running).toBe(true);
  const indicator = page.getByTestId("pipeline-indicator");
  await expect(indicator).toHaveAttribute("data-state", /^(normal|attention)$/);
  await expect(indicator).not.toContainText("Pipeline stopped");
  await page.screenshot({ path: test.info().outputPath("pipeline-live.png") });
});
