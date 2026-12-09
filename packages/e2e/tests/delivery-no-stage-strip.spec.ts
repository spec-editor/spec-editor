import { expect, type Page, type Route } from "@playwright/test";
import { test } from "./console-guard.js";
import { openView, step } from "./helpers.js";

/**
 * The Delivery Board shows no stage strip above the lanes and no phase chip
 * outside a card; the stages stay in the Path tab of the right panel. The
 * board answer is stubbed so the cards are known.
 *
 * @implements CON-203
 */
const EVENT_AT = "2026-11-10T09:30:00.000Z";
const row = (element: string, source: string, over: Record<string, unknown> = {}) => ({
  element, source, plan: null, where_now: { state: "waiting" }, last_plan_event: EVENT_AT, title: `Title ${element}`,
  next_step: "claim_task", question_id: null, ...over,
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
        lanes: [
          { lane: "coding", count: 1, rows: [row("COM-P1", "SRC-P1")] },
          { lane: "analysis", count: 1, rows: [row("COM-P2", "SRC-P2", { where_now: { state: "running" } })] },
        ],
      });
    }
    if (name === "read_element") {
      return reply(route, body.id, { aspect: "sources", element_type: "source", title: `Title ${body.params.arguments?.element_id}`, derived_from: [], attributes: {} });
    }
    return route.fallback();
  });
}

test("CON-203: Board shows no stage strip and no phase chip outside cards; Path tab keeps stages @delivery-no-stage-strip", async ({ page }) => {
  const consoleErrors: string[] = [];
  page.on("console", (m) => { if (m.type() === "error") consoleErrors.push(m.text()); });
  page.on("pageerror", (e) => consoleErrors.push(e.message));
  await stubBoard(page);
  await openView(page, "board");
  await page.getByTestId("delivery-tab-board").click();
  await expect(page.getByTestId("delivery-board")).toBeVisible({ timeout: 15_000 });
  await expect(page.getByTestId("delivery-row")).not.toHaveCount(0);

  // No stage strip above the lanes and no phase chip outside a card.
  await expect(page.locator('[data-spec-id="WID-089"]')).toHaveCount(0);
  await expect(page.locator('[data-testid^="lifecycle-stage-"]')).toHaveCount(0);
  const strayChips = await page.getByTestId("delivery-board").evaluate((board) =>
    [...board.querySelectorAll('[data-testid*="phase" i], [data-testid*="stage" i]')].filter((el) => !el.closest('[data-testid="delivery-row"]')).length);
  expect(strayChips, "phase/stage chips outside cards").toBe(0);

  // The stages stay in the Path tab.
  await page.getByTestId("delivery-tab-features").click();
  await page.locator('[data-feature="SRC-P1"]').getByTestId("features-title").click();
  await page.getByTestId("inspector-tab-path").click();
  await expect(page.getByTestId("path-tab")).toBeVisible();
  await expect(page.getByTestId("path-step").filter({ hasText: /^\s*Analysis\b/ })).toHaveCount(1);
  await expect(page.getByTestId("path-step").filter({ hasText: /^\s*Coding\b/ })).toHaveCount(1);

  await step(page, null, "delivery-no-stage-strip");
  expect(consoleErrors, "no console errors").toEqual([]);
});
