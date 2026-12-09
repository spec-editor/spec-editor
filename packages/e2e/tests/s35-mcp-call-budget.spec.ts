import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { openView } from "./helpers.js";

/**
 * S35 — page MCP call budget (REQ-073): ≤ 30 MCP calls in the first 10 s.
 *
 * @implements REQ-073
 */
test("S35 the page stays within 30 MCP calls in 10 s @mcp-call-budget", async ({ page }) => {
  let calls = 0;
  const errors: string[] = [];
  page.on("request", (r) => {
    if (r.method() === "POST" && /mcp/i.test(r.url())) calls++;
  });
  page.on("pageerror", (e) => errors.push(e.message));
  await openView(page, "trace");
  await page.waitForTimeout(10_000);
  expect(calls).toBeLessThanOrEqual(30);
  expect(errors).toEqual([]);
});
