import type { Request } from "@playwright/test";
import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { OSS_ELEMENT_VIEW_AXES, openElementViewByUrl } from "./helpers.js";

/** One MCP tool call must answer within this long (REQ-099). */
const TOOL_BUDGET_MS = 2_000;
/** How long the screen is observed after its root rendered, so late load calls are seen. */
const SETTLE_MS = 3_000;

interface ToolCall {
  tool: string;
  startedAt: number;
  durationMs: number | null;
}

/** Name of the MCP tool a POST /mcp request calls, or null for any other request. */
function toolOf(request: Request): string | null {
  if (request.method() !== "POST" || new URL(request.url()).pathname !== "/mcp") return null;
  try {
    const body = JSON.parse(request.postData() ?? "{}") as { method?: string; params?: { name?: string } };
    return body.method === "tools/call" ? (body.params?.name ?? null) : null;
  } catch {
    return null;
  }
}

/**
 * Opens each of the six time × media screens and checks the calls it fires at
 * load: every one answers within 2 s, none is called twice, the console has no
 * error and the screen shows no loading-timeout state. A screenshot of each
 * screen is attached to the report.
 *
 * @implements REQ-099
 */
test.describe("@screen-load-budget six time × media screens load within budget", () => {
  for (const axes of OSS_ELEMENT_VIEW_AXES) {
    test(`@screen-load-budget ${axes.time} × ${axes.media}`, async ({ page }, testInfo) => {
      const calls: ToolCall[] = [];
      const pending = new Map<Request, ToolCall>();
      const consoleErrors: string[] = [];

      page.on("request", (request) => {
        const tool = toolOf(request);
        if (!tool) return;
        const call: ToolCall = { tool, startedAt: Date.now(), durationMs: null };
        pending.set(request, call);
        calls.push(call);
      });
      const finish = (request: Request) => {
        const call = pending.get(request);
        if (call) call.durationMs = Date.now() - call.startedAt;
      };
      page.on("requestfinished", finish);
      page.on("requestfailed", finish);
      page.on("console", (msg) => {
        if (msg.type() === "error") consoleErrors.push(msg.text());
      });

      // The element card (design × text) only renders for a selected element.
      await openElementViewByUrl(page, {
        elementId: "MOD-1",
        time: axes.time,
        media: axes.media,
        viewTestId: axes.viewTestId,
      });
      await page.waitForTimeout(SETTLE_MS);

      await testInfo.attach(`${axes.time}-${axes.media}.png`, {
        body: await page.screenshot({ fullPage: true }),
        contentType: "image/png",
      });

      expect(calls.length, "the screen fired no MCP tool call at load").toBeGreaterThan(0);

      const slow = calls.filter((c) => c.durationMs === null || c.durationMs > TOOL_BUDGET_MS);
      expect(
        slow.map((c) => `${c.tool}: ${c.durationMs === null ? "no answer" : `${c.durationMs} ms`}`),
        `load-time calls over ${TOOL_BUDGET_MS} ms`,
      ).toEqual([]);

      const counts = new Map<string, number>();
      for (const c of calls) counts.set(c.tool, (counts.get(c.tool) ?? 0) + 1);
      expect(
        [...counts].filter(([, n]) => n > 1).map(([tool, n]) => `${tool} x${n}`),
        "tools called more than once at load",
      ).toEqual([]);

      expect(consoleErrors, "console errors").toEqual([]);
      await expect(page.getByTestId("loading-timeout")).toHaveCount(0);
    });
  }
});
