import { execFileSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { mcpHeaders } from "./helpers.js";

/** The real timeline pool must agree with the project's account configuration. */
test("live timeline pool follows local.yaml @pool-config-live", async ({ page }) => {
  const url = process.env.SPEC_EDITOR_LIVE_UI_URL;
  test.skip(!url, "Set SPEC_EDITOR_LIVE_UI_URL to check a running installation");
  const root = fileURLToPath(new URL("../../../", import.meta.url));
  const configured: { provider: string; account_id: string }[] = JSON.parse(execFileSync(
    `${root}.venv/bin/python`, ["-c",
      "import json,yaml; c=yaml.safe_load(open('local.yaml')); print(json.dumps([{k:r[k] for k in ['provider','account_id']} for r in c['llm']['models']]))"],
    { cwd: root, encoding: "utf8" },
  ));
  expect(configured.length).toBeGreaterThan(0);
  await page.goto(url!);
  const port = await page.evaluate(() =>
    (window as unknown as { __SPEC_EDITOR_MCP_PORT__: number }).__SPEC_EDITOR_MCP_PORT__);
  const response = await page.request.post(`http://127.0.0.1:${port}/mcp`, {
    headers: mcpHeaders(),
    data: { jsonrpc: "2.0", id: 1, method: "tools/call", params: {
      name: "pool_records_get", arguments: {},
    } },
  });
  expect(response.ok()).toBeTruthy();
  const answer = await response.json();
  const pool = JSON.parse(answer.result.content[0].text);
  const key = (r: { provider: string; account_id: string }) => `${r.provider}/${r.account_id}`;
  expect(pool.records.map(key).sort()).toEqual(configured.map(key).sort());
  for (const active of pool.active) expect(configured.map(key)).toContain(key(active));
  const rows = page.getByTestId("pipeline-pool-row");
  await expect(rows).toHaveCount(configured.length);
  expect((await rows.locator("td:first-child").allTextContents()).sort())
    .toEqual(configured.map(r => r.account_id).sort());
  await page.screenshot({ path: test.info().outputPath("pool-config-live.png") });
});
