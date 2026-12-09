import { expect, type Page, type Route } from "@playwright/test";
import { test } from "./console-guard.js";
import { openView, step } from "./helpers.js";

/**
 * Delivery «Path» tab of the right inspector: the chain with states and
 * times, step links, live update on an emitted journal event, the BLOCKS
 * banner with two blocking prerequisites, and no time-to-done estimate.
 * The board answer is stubbed so the rows are known; the SSE stream is
 * replaced by a fake EventSource so a journal event can be emitted.
 *
 * @implements CON-175
 * @implements CON-176
 * @implements CON-177
 */
const row = (element: string, source: string, over: Record<string, unknown> = {}) => ({
  element, source, plan: null, where_now: { state: "waiting" }, last_plan_event: null, title: `Title ${element}`,
  next_step: "claim_task", question_id: null, ...over,
});

const EVENT_AT = "2026-11-10T09:30:00.000Z";

async function stubBoard(page: Page): Promise<{ finishP3: () => void }> {
  let p3Done = false;
  const reply = (route: Route, id: unknown, payload: unknown) =>
    route.fulfill({ contentType: "application/json", json: { jsonrpc: "2.0", id, result: { content: [{ type: "text", text: JSON.stringify(payload) }] } } });
  await page.route("**/mcp", async (route) => {
    const body = route.request().postDataJSON();
    const name = body?.params?.name;
    if (name === "delivery_board") {
      return reply(route, body.id, {
        available: true, window: "7d", stand: {},
        lanes: [
          { lane: "coding", count: 1, rows: [row("COM-P1", "SRC-P1", { where_now: { state: "waiting", blocked_by: ["COM-P2", "COM-P3"] }, last_plan_event: EVENT_AT })] },
          { lane: "analysis", count: 1, rows: [row("COM-P2", "SRC-P2", { where_now: { state: "running" }, last_plan_event: EVENT_AT })] },
          { lane: "manager", count: 1, rows: [row("COM-P3", "SRC-P3", p3Done ? { status: "confirmed", confirmed_at: EVENT_AT } : {})] },
        ],
      });
    }
    if (name === "read_element") {
      return reply(route, body.id, { aspect: "sources", element_type: "source", title: `Title ${body.params.arguments?.element_id}`, derived_from: [], attributes: {} });
    }
    return route.fallback();
  });
  return { finishP3: () => { p3Done = true; } };
}

async function stubEventSource(page: Page): Promise<void> {
  await page.addInitScript(`
    window.__fakeEventSources = [];
    class FakeEventSource {
      constructor(url) { this.url = url; this.listeners = {}; window.__fakeEventSources.push(this); }
      addEventListener(type, cb) { (this.listeners[type] ||= []).push(cb); }
      removeEventListener(type, cb) { this.listeners[type] = (this.listeners[type] || []).filter((l) => l !== cb); }
      close() {}
    }
    window.EventSource = FakeEventSource;
  `);
}

async function emitJournalEvent(page: Page, event: Record<string, unknown>): Promise<void> {
  await page.evaluate((data) => {
    const sources = (window as unknown as { __fakeEventSources: Array<{ listeners: Record<string, Array<(e: MessageEvent) => void>> }> }).__fakeEventSources;
    const messageEvent = { data: JSON.stringify(data) } as MessageEvent;
    for (const s of sources ?? []) for (const l of s.listeners?.["journal_event"] ?? []) l(messageEvent);
  }, event);
}

async function openPath(page: Page): Promise<void> {
  await stubEventSource(page);
  await openView(page, "board");
  await page.getByTestId("delivery-tab-features").click();
  await page.locator('[data-feature="SRC-P1"]').getByTestId("features-title").click();
  await page.getByTestId("inspector-tab-path").click();
  await expect(page.getByTestId("path-tab")).toBeVisible();
}

test("CON-175 CON-176 CON-177: Path tab chain, BLOCKS banner, links, live update, no estimate @delivery-path-tab", async ({ page }) => {
  const consoleErrors: string[] = [];
  page.on("console", (m) => { if (m.type() === "error") consoleErrors.push(m.text()); });
  page.on("pageerror", (e) => consoleErrors.push(e.message));
  const stub = await stubBoard(page);
  await openPath(page);

  // Chain: two open prerequisites, then Analysis … Done, each with a state.
  const steps = page.getByTestId("path-step");
  await expect(steps).toHaveCount(8);
  await expect(steps.nth(0)).toContainText("COM-P2");
  await expect(steps.nth(0)).toHaveAttribute("data-state", "running");
  await expect(steps.nth(1)).toContainText("COM-P3");
  await expect(steps.nth(1)).toHaveAttribute("data-state", "waiting");
  await expect(steps.filter({ hasText: /^\s*Coding\b/ })).toHaveAttribute("data-state", "waiting");
  await expect(steps.filter({ hasText: /^\s*Analysis\b/ })).toHaveAttribute("data-state", "done");
  await expect(steps.filter({ hasText: /^\s*Release\b/ })).toHaveAttribute("data-state", "not_started");
  await expect(steps.nth(0).getByTestId("path-step-time")).toBeVisible();

  // BLOCKS marking and the banner with two blockers.
  await expect(page.getByTestId("path-blockers-banner")).toContainText("2 prerequisites block");
  await expect(page.getByTestId("path-step-blocks")).toHaveCount(1);
  await expect(page.getByTestId("path-step-blocks")).toContainText("BLOCKS: declared dependency");

  // No time-to-done estimate anywhere in the tab.
  await expect(page.getByTestId("path-tab")).not.toContainText(/estimate|ETA|remaining|time to done|time-to-done/i);
  await step(page, null, "delivery-path-tab-chain");

  // Live update: a prerequisite finishes, the emitted event reloads the chain.
  stub.finishP3();
  await emitJournalEvent(page, { seq: 1, kind: "delivery/update", ts: EVENT_AT, elements: ["COM-P3"], payload: {} });
  await expect(page.getByTestId("path-blockers-banner")).toContainText("1 prerequisite blocks", { timeout: 15_000 });
  await expect(page.getByTestId("path-step").nth(1)).toHaveAttribute("data-state", "done");
  await step(page, null, "delivery-path-tab-live-update");

  // Step link navigates to the prerequisite's own path.
  await page.getByTestId("path-step-link").first().click();
  await page.getByTestId("inspector-tab-path").click();
  await expect(page.getByTestId("path-blockers-banner")).toHaveCount(0);
  await expect(page.getByTestId("path-step").filter({ hasText: /^\s*Analysis\b/ })).toHaveAttribute("data-state", "running");
  await step(page, null, "delivery-path-tab-step-link");

  expect(consoleErrors, "no console errors").toEqual([]);
});

/** @implements CON-176 */
test("CON-176: two blocking prerequisites give a banner of 2 and a BLOCKS step with its reason @delivery-path-blocks", async ({ page }) => {
  const consoleErrors: string[] = [];
  page.on("console", (m) => { if (m.type() === "error") consoleErrors.push(m.text()); });
  page.on("pageerror", (e) => consoleErrors.push(e.message));
  await stubBoard(page);
  await openPath(page);

  await expect(page.getByTestId("path-blockers-banner")).toContainText("2 prerequisites block");
  const blocks = page.getByTestId("path-step-blocks");
  await expect(blocks).toHaveCount(1);
  await expect(blocks).toContainText("BLOCKS: declared dependency");
  await expect(page.getByTestId("path-step").filter({ has: blocks })).toContainText("Coding");
  await step(page, null, "delivery-path-blocks");

  expect(consoleErrors, "no console errors").toEqual([]);
});

/** @implements CON-177 */
test("CON-177: the Path tab shows step states and no time-to-done estimate @delivery-path-no-estimate", async ({ page }) => {
  const consoleErrors: string[] = [];
  page.on("console", (m) => { if (m.type() === "error") consoleErrors.push(m.text()); });
  page.on("pageerror", (e) => consoleErrors.push(e.message));
  await stubBoard(page);
  await openPath(page);

  const states = page.getByTestId("path-step-state");
  await expect(states).toHaveCount(8);
  for (const text of await states.allTextContents()) expect(text).toMatch(/^(done|running|waiting|not started)$/);
  await expect(page.getByTestId("path-tab")).not.toContainText(/estimate|ETA|remaining|time to done|time-to-done/i);
  await step(page, null, "delivery-path-no-estimate");

  expect(consoleErrors, "no console errors").toEqual([]);
});
