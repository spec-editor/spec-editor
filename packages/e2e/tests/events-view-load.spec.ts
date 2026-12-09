import { expect, type Page } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl } from "./helpers.js";

/**
 * SRC-BUG-1488: the Run × Dynamic Events view (run-events) at first load.
 * Each test attaches a screenshot and asserts the page raised no console errors.
 * @implements REQ-416
 * @implements REQ-417
 * @implements REQ-418
 */
const ELEMENT = "COM-546";
const BOUND_MS = 2000;

function watch(page: Page) {
  const errors: string[] = [];
  const calls: Array<{ name: string; at: number }> = [];
  const timings: Array<{ name: string; ms: number }> = [];
  const started = new Map<unknown, { name: string; t: number }>();
  page.on("console", (m) => { if (m.type() === "error") errors.push(m.text()); });
  page.on("pageerror", (e) => errors.push(e.message));
  page.on("request", (r) => {
    if (r.method() !== "POST" || !new URL(r.url()).pathname.endsWith("/mcp")) return;
    const body = r.postDataJSON();
    if (body?.method !== "tools/call") return;
    calls.push({ name: body.params.name, at: Date.now() });
    started.set(r, { name: body.params.name, t: Date.now() });
  });
  page.on("requestfinished", (r) => {
    const s = started.get(r);
    if (s) timings.push({ name: s.name, ms: Date.now() - s.t });
  });
  return { errors, calls, timings };
}

const openEvents = (page: Page, elementId?: string) =>
  openElementViewByUrl(page, { elementId, time: "run", media: "dynamic", view: "run-events", viewTestId: "view-event-graph" });

test(`Events view first load with element=${ELEMENT}: every MCP call answers within 2 s @events-view-load-budget`, async ({ page }, testInfo) => {
  const w = watch(page);
  await openEvents(page, ELEMENT);
  await expect(page.getByTestId("event-graph-loading")).toHaveCount(0, { timeout: BOUND_MS });
  await expect.poll(() => w.timings.length, { timeout: 5000 }).toBeGreaterThan(0);
  await page.waitForTimeout(500);
  for (const t of w.timings) expect(t.ms, `${t.name} answered in ${t.ms} ms`).toBeLessThan(BOUND_MS);
  expect(w.errors).toEqual([]);
  await testInfo.attach("screen", { body: await page.screenshot(), contentType: "image/png" });
});

test("Events view makes no inbox call 45 s after Zoom out @events-no-inbox-poll", async ({ page }, testInfo) => {
  test.setTimeout(120_000);
  const w = watch(page);
  await openEvents(page, ELEMENT);
  await page.getByTestId("event-graph-zoom-out").click();
  const mark = Date.now();
  await page.waitForTimeout(45_000);
  const polled = w.calls.filter((c) => c.name === "inbox" && c.at >= mark);
  expect(polled, "no inbox call after Zoom out").toHaveLength(0);
  expect(w.errors).toEqual([]);
  await testInfo.attach("screen", { body: await page.screenshot(), contentType: "image/png" });
});

test("Events view Lineage column fits 1440×900, controls styled, empty state names the element @events-element-layout", async ({ page }, testInfo) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  const w = watch(page);
  await openEvents(page, ELEMENT);
  const panel = page.getByTestId("lineage-panel");
  await expect(panel).toBeVisible();
  await expect(panel.getByTestId("lineage-parents").or(panel.getByTestId("lineage-empty"))
    .or(panel.getByTestId("lineage-siblings")).first()).toBeVisible();
  const box = await panel.boundingBox();
  expect(box!.x).toBeGreaterThanOrEqual(0);
  expect(box!.x + box!.width).toBeLessThanOrEqual(1440);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(1440);
  const buttons = panel.locator("button");
  for (let i = 0; i < await buttons.count(); i++) {
    const style = await buttons.nth(i).evaluate((el) => {
      const s = getComputedStyle(el);
      return { cls: el.className, bg: s.backgroundColor, border: s.borderTopWidth };
    });
    expect(style.cls, "shared button style").toContain("toolbar-btn");
  }
  await testInfo.attach("screen-with-lineage", { body: await page.screenshot(), contentType: "image/png" });

  // A lone element with no relatives: the empty state names it.
  await page.route("**/mcp", async (route) => {
    const body = route.request().postDataJSON();
    if (body?.params?.name !== "list_all_elements") return route.continue();
    const elements = [{ id: ELEMENT, title: "Lone", element_type: "component", aspect: "components", status: "draft", parent: null, children: [], relationships: {} }];
    await route.fulfill({ contentType: "application/json", body: JSON.stringify({ jsonrpc: "2.0", id: body.id,
      result: { content: [{ type: "text", text: JSON.stringify({ elements, total: 1 }) }] } }) });
  });
  await page.reload({ waitUntil: "load" });
  const empty = page.getByTestId("lineage-empty");
  await expect(empty).toBeVisible();
  await expect(empty).toContainText(ELEMENT);
  expect(w.errors).toEqual([]);
  await testInfo.attach("screen-empty", { body: await page.screenshot(), contentType: "image/png" });
});
