import { expect, type Page, type Route } from "@playwright/test";
import { test } from "./console-guard.js";
import { openView, step } from "./helpers.js";

/**
 * Delivery cost and time: the Features list shows the equivalent cost and lead
 * time per feature, the Path tab the time of each step, a Board card the
 * tokens and time of its task. The values come from the stubbed server answer;
 * a missing value is the no-data mark, not 0.
 *
 * @implements COM-2340
 */
const row = (element: string, source: string, usage: unknown, over: Record<string, unknown> = {}) => ({
  element, source, plan: null, where_now: { state: "waiting" }, last_plan_event: null, title: `Title ${element}`,
  next_step: "claim_task", question_id: null, usage, ...over,
});

async function stubBoard(page: Page): Promise<void> {
  const reply = (route: Route, id: unknown, payload: unknown) =>
    route.fulfill({ contentType: "application/json", json: { jsonrpc: "2.0", id, result: { content: [{ type: "text", text: JSON.stringify(payload) }] } } });
  await page.route("**/mcp", async (route) => {
    const body = route.request().postDataJSON();
    const name = body?.params?.name;
    if (name === "delivery_board") {
      return reply(route, body.id, {
        available: true, window: "7d", stand: {},
        feature_usage: {
          "SRC-C1": { tokens: 1500, cost_usd: 1.5, time_s: 125 },
          "SRC-C2": { tokens: null, cost_usd: null, time_s: null },
        },
        lanes: [
          { lane: "coding", count: 2, rows: [
            row("COM-C1", "SRC-C1", { tokens: 1500, cost_usd: 1.5, time_s: 125 }),
            row("COM-C2", "SRC-C2", { tokens: null, cost_usd: null, time_s: null }),
          ] },
        ],
      });
    }
    if (name === "read_element") {
      return reply(route, body.id, { aspect: "sources", element_type: "source", title: `Title ${body.params.arguments?.element_id}`, derived_from: [], attributes: {} });
    }
    return route.fallback();
  });
}

test("COM-2340: cost and lead time in Features, step times in Path, tokens and time on a Board card @cost-lead-time", async ({ page }) => {
  const consoleErrors: string[] = [];
  page.on("console", (m) => { if (m.type() === "error") consoleErrors.push(m.text()); });
  page.on("pageerror", (e) => consoleErrors.push(e.message));
  await stubBoard(page);
  await openView(page, "board");

  await page.getByTestId("delivery-tab-features").click();
  const f1 = page.locator('[data-feature="SRC-C1"]');
  await expect(f1.getByTestId("features-cost")).toHaveText("$1.50");
  await expect(f1.getByTestId("features-lead-time")).toHaveText("2 min 5 s");
  // No data is the explicit mark, never 0.
  const f2 = page.locator('[data-feature="SRC-C2"]');
  await expect(f2.getByTestId("features-cost")).toHaveText("n/a");
  await expect(f2.getByTestId("features-lead-time")).toHaveText("n/a");
  await step(page, null, "cost-lead-time-features");

  await f1.getByTestId("features-title").click();
  await page.getByTestId("inspector-tab-path").click();
  await expect(page.getByTestId("path-tab")).toBeVisible();
  await expect(page.getByTestId("path-step-duration").filter({ hasText: "2 min 5 s" })).toHaveCount(1);
  await step(page, null, "cost-lead-time-path");

  await page.getByTestId("delivery-tab-board").click();
  const card = page.getByTestId("delivery-row").filter({ hasText: "COM-C1" });
  await expect(card.getByTestId("delivery-usage")).toHaveText("1500 tok · 2 min 5 s");
  await expect(page.getByTestId("delivery-row").filter({ hasText: "COM-C2" }).getByTestId("delivery-usage")).toHaveText("n/a · n/a");
  await step(page, null, "cost-lead-time-board");

  expect(consoleErrors).toEqual([]);
});
