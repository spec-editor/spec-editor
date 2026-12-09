import { expect, type Page } from "@playwright/test";
import { test } from "./console-guard.js";
import { OSS_ELEMENT_VIEW_AXES, openElementViewByUrl } from "./helpers.js";

/**
 * Shell load order — mounting the time × media shell requests neither
 * `agent_health`, `pool_records_get` nor `economy_get`; only a screen that
 * renders their data (Agents, Ops, Delivery) requests them, and only after
 * its main panel's own data request has answered. Each screen's screenshot
 * matches its reference.
 *
 * @implements WID-102
 * @implements COM-915
 */
const PIPELINE_TOOLS = ["agent_health", "pool_records_get", "economy_get"];
const SETTLE_MS = 3_000;

interface Call {
  tool: string;
  startedAt: number;
  answeredAt?: number;
}

function recordCalls(page: Page): Call[] {
  const calls: Call[] = [];
  const byRequest = new Map<object, Call>();
  page.on("request", (r) => {
    if (r.method() !== "POST" || !/mcp/i.test(r.url())) return;
    let tool = "";
    try {
      tool = (JSON.parse(r.postData() ?? "{}") as { params?: { name?: string } }).params?.name ?? "";
    } catch {
      return;
    }
    const call: Call = { tool, startedAt: Date.now() };
    calls.push(call);
    byRequest.set(r, call);
  });
  page.on("requestfinished", (r) => {
    const call = byRequest.get(r);
    if (call) call.answeredAt = Date.now();
  });
  return calls;
}

const pipelineCalls = (calls: Call[]) => calls.filter((c) => PIPELINE_TOOLS.includes(c.tool));

// design × image / dynamic open deferred graph views, so only design × text is covered.
for (const axes of OSS_ELEMENT_VIEW_AXES.filter((a) => a.time !== "design" || a.media === "text")) {
  test(`${axes.time} × ${axes.media} never requests the pipeline calls @shell-load-order`, async ({ page }) => {
    const calls = recordCalls(page);
    await openElementViewByUrl(page, { elementId: "MOD-1", ...axes });
    await page.waitForTimeout(SETTLE_MS);
    expect(calls.length, "the screen fired no MCP call at load").toBeGreaterThan(0);
    expect(pipelineCalls(calls).map((c) => c.tool)).toEqual([]);
    // run × dynamic: the event graph's time-axis ticks name wall-clock hours, so they are masked.
    await expect(page).toHaveScreenshot(`shell-load-order-${axes.time}-${axes.media}.png`, {
      maxDiffPixelRatio: 0.05,
      mask: [page.locator('[data-testid="event-graph-axis-x"]')],
    });
  });
}

const DATA_SCREENS = [
  { name: "Agents", tab: "Agents", mainTools: ["journal_query"] },
  { name: "Delivery", tab: "Delivery", mainTools: ["delivery_board"] },
];

for (const screen of DATA_SCREENS) {
  test(`${screen.name} requests the pipeline calls only after its main data @shell-load-order`, async ({ page }) => {
    const calls = recordCalls(page);
    await openElementViewByUrl(page, { time: "design", media: "dynamic" });
    await page.waitForTimeout(SETTLE_MS / 3);
    expect(pipelineCalls(calls).map((c) => c.tool), "shell mount requested pipeline calls").toEqual([]);

    const tab = page.getByRole("tab", { name: screen.tab }).or(page.getByRole("button", { name: screen.tab }));
    await tab.first().click();
    await page.waitForTimeout(SETTLE_MS);

    const main = calls.filter((c) => screen.mainTools.includes(c.tool) && c.answeredAt !== undefined);
    expect(main.length, `${screen.name} fired no main-panel call`).toBeGreaterThan(0);
    const mainAnsweredAt = Math.min(...main.map((c) => c.answeredAt as number));
    for (const c of pipelineCalls(calls)) {
      expect(c.startedAt, `${c.tool} started before ${screen.name}'s main data answered`).toBeGreaterThanOrEqual(mainAnsweredAt);
    }
    await expect(page).toHaveScreenshot(`shell-load-order-${screen.name.toLowerCase()}.png`, { maxDiffPixelRatio: 0.05 });
  });
}
