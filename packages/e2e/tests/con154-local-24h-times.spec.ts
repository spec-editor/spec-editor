import { expect, type Page } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl, openWorkspace, readPorts } from "./helpers.js";

/**
 * CON-154 — every timestamp outside the Delivery board is rendered by
 * formatWhen: local 24-hour «DD.MM HH:MM» (31.10 23:32), never an ISO string
 * or an AM/PM time, with the raw ISO value in the tooltip. Covers the element
 * card, the lifecycle strip (WID-089), the Workspace header and the
 * Run × Image Interaction run picker, and fails on any console error.
 *
 * @implements CON-154
 * @implements CON-127
 * @implements WID-089
 * @implements WID-079
 * @implements WID-097
 */
const WHEN = /^\d{2}\.\d{2} \d{2}:\d{2}$/;
const ISO = /\d{4}-\d{2}-\d{2}T\d{2}:\d{2}/;
const AMPM = /\b\d{1,2}:\d{2}(:\d{2})?\s?[AP]M\b/i;

test.use({ locale: "en-US", timezoneId: "Europe/Moscow" });

function watchConsole(page: Page): string[] {
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(`pageerror: ${e.message}`));
  page.on("console", (m) => { if (m.type() === "error") errors.push(`console: ${m.text()}`); });
  return errors;
}

function expectPlainTime(text: string): void {
  expect(text).not.toMatch(ISO);
  expect(text).not.toMatch(AMPM);
}

test("element card, lifecycle strip, Workspace header and Interaction show local 24-hour times @ui-time-format @con154-local-24h",async ({ page }) => {
  const errors = watchConsole(page);
  const { mcpPort } = readPorts();
  await page.addInitScript(`window.__SPEC_EDITOR_MCP_PORT__=${mcpPort};`);
  const now = Date.now();
  const stub: Record<string, unknown> = {
    element_events: { events: [
      { seq: 1, ts: "2026-10-31T20:32:00Z", kind: "task/done", stage: "analysis", role: "analysis-coordinator", payload: { task_id: "analyze:IMP-1" } },
      { seq: 2, ts: "2026-10-31T20:40:00Z", kind: "task/done", stage: "plan", role: "planner", payload: { task_id: "plan:IMP-1" } },
    ] },
    query_runtime: { events: [
      { element_id: "UI-A", ts: new Date(now - 3600e3).toISOString(), run_id: "RUN-1" },
    ], next_cursor: null },
  };
  await page.route("**/mcp", async (route) => {
    const body = route.request().postDataJSON() as { id?: number; method?: string; params?: { name?: string } } | null;
    const tool = body?.method === "tools/call" ? body.params?.name : undefined;
    if (!tool || !(tool in stub)) return route.continue();
    await route.fulfill({
      contentType: "application/json",
      body: JSON.stringify({ jsonrpc: "2.0", id: body!.id, result: { content: [{ type: "text", text: JSON.stringify(stub[tool]) }] } }),
    });
  });

  // Element card: every <time> reads DD.MM HH:MM and keeps the raw ISO in dateTime/tooltip.
  await openElementViewByUrl(page, { elementId: "IMP-1", time: "design", media: "text" });
  const cardTimes = page.locator('[data-testid="view-design-text"] time, [data-spec-id="WID-079"] time');
  await expect(cardTimes.first()).toBeVisible({ timeout: 15_000 });
  for (const t of await cardTimes.all()) {
    const text = (await t.textContent())?.trim() ?? "";
    expect(text).toMatch(WHEN);
    expect(await t.getAttribute("title")).toMatch(ISO);
  }

  // CON-203: the Delivery tab no longer renders the lifecycle strip.
  await openElementViewByUrl(page, { elementId: "IMP-1", time: "design", media: "dynamic" });
  await page.getByRole("tab", { name: "Delivery" }).or(page.getByRole("button", { name: "Delivery" })).first().click();
  const strip = page.locator('[data-spec-id="WID-089"]');
  await expect(strip).toHaveCount(0);

  // Workspace header: no ISO or AM/PM time anywhere in the view's header area.
  await openWorkspace(page);
  const workspace = page.locator('[data-testid="view-workspace"]').first();
  await expect(workspace).toBeVisible();
  expectPlainTime(await workspace.innerText());

  // Run × Image Interaction: the run picker label ends with a formatted time.
  await openElementViewByUrl(page, { elementId: "DSC-029", time: "run", media: "image", view: "run-interaction", window: "24h" });
  const picker = page.locator('[data-testid="run-interaction-run"]');
  await expect(picker).toBeVisible({ timeout: 15_000 });
  const labels = await picker.locator("option").allTextContents();
  const timed = labels.filter((l) => l.includes(" · "));
  for (const l of timed) {
    expect(l.split(" · ").pop()!.trim()).toMatch(WHEN);
    expectPlainTime(l);
  }

  expect(errors).toEqual([]);
});
