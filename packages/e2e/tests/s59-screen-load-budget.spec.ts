import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { OSS_ELEMENT_VIEW_AXES, openElementViewByUrl } from "./helpers.js";

/**
 * S59 — every MCP call a time × media screen fires at load answers within
 * 2 s, including when the screen fires them at once, and no main panel
 * falls into LoadingState's timeout state (REQ-099).
 *
 * @implements REQ-099
 */
const CALL_BUDGET_MS = 2_000;
const SETTLE_MS = 3_000;

for (const axes of OSS_ELEMENT_VIEW_AXES) {
  test(`S59 ${axes.time} × ${axes.media} answers every load call within 2 s @screen-load-budget`, async ({ page }, testInfo) => {
    const started = new Map<object, { tool: string; at: number }>();
    const slow: string[] = [];
    let seen = 0;
    const calls = new Map<string, number>();
    const consoleErrors: string[] = [];
    page.on("console", (m) => {
      if (m.type() === "error") consoleErrors.push(m.text());
    });
    const finish = (r: { method(): string }, failed: boolean) => {
      const call = started.get(r);
      if (!call) return;
      started.delete(r);
      const ms = Date.now() - call.at;
      if (failed || ms > CALL_BUDGET_MS) slow.push(`${call.tool}: ${failed ? "failed" : `${ms} ms`}`);
    };
    page.on("request", (r) => {
      if (r.method() !== "POST" || !/mcp/i.test(r.url())) return;
      let tool = r.url();
      try {
        tool = (JSON.parse(r.postData() ?? "{}") as { params?: { name?: string } }).params?.name ?? tool;
      } catch {
        // not a JSON-RPC body; keep the URL as the label
      }
      seen++;
      calls.set(tool, (calls.get(tool) ?? 0) + 1);
      started.set(r, { tool, at: Date.now() });
    });
    page.on("requestfinished", (r) => finish(r, false));
    page.on("requestfailed", (r) => finish(r, true));

    await openElementViewByUrl(page, { elementId: "MOD-1", ...axes });
    await page.waitForTimeout(SETTLE_MS);

    const now = Date.now();
    for (const { tool, at } of started.values()) {
      if (now - at > CALL_BUDGET_MS) slow.push(`${tool}: still pending after ${now - at} ms`);
    }
    expect(seen, "the screen fired no MCP call at load").toBeGreaterThan(0);
    expect(slow, `MCP calls over ${CALL_BUDGET_MS} ms on ${axes.time} × ${axes.media}`).toEqual([]);
    await expect(page.locator('[data-testid="loading-timeout"]')).toHaveCount(0);
    const repeated = [...calls].filter(([, n]) => n > 1).map(([tool, n]) => `${tool} x${n}`);
    expect(repeated, `load-time tools called more than once on ${axes.time} × ${axes.media}`).toEqual([]);
    expect(consoleErrors, `console errors on ${axes.time} × ${axes.media}`).toEqual([]);
    await testInfo.attach(`${axes.time}-${axes.media}`, { body: await page.screenshot(), contentType: "image/png" });
  });
}
