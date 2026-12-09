import { expect, type Route } from "@playwright/test";
import { test } from "./console-guard.js";
import { openView, step } from "./helpers.js";

/**
 * COM-2414.show_stall_kpis: the duty panel shows stalls per day and time to
 * recovery of the pipeline's own remedies, without a target, and Refresh reads
 * them again, without console errors or error toasts.
 *
 * @implements COM-2414
 */
const DAY = new Date(Date.UTC(2026, 10, 15, 12)).toISOString().slice(0, 10);
const values = (stalls: number, recovery: number) => ({
  stalls_per_day: { unit: "per day", value: stalls, deviation: null, history: [{ day: DAY, value: stalls }] },
  time_to_recovery: { unit: "min", value: recovery, deviation: null, history: [{ day: DAY, value: recovery }] },
});

test("Stall KPIs show stalls per day and time to recovery, read again on Refresh @stall-kpis", async ({ page }) => {
  const errors: string[] = [];
  page.on("console", (message) => {
    if (message.type() === "error") errors.push(message.text());
  });
  let refreshed = false;
  await page.route("**/mcp", async (route: Route) => {
    let body: { id?: number; params?: { name?: string } } | undefined;
    try {
      body = route.request().postDataJSON();
    } catch {
      body = undefined;
    }
    if (body?.params?.name !== "kpi_values") return route.fallback();
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        jsonrpc: "2.0",
        id: body.id,
        result: { content: [{ type: "text", text: JSON.stringify({ kpi_values: refreshed ? values(2, 9) : values(5, 14) }) }] },
      }),
    });
  });

  await openView(page, "inbox");
  const kpis = page.locator('[data-testid="stall-kpis"]').first();
  await expect(kpis).toBeVisible();
  const stalls = kpis.locator('[data-kpi-id="stalls_per_day"] [data-testid="stall-kpi-value"]');
  const recovery = kpis.locator('[data-kpi-id="time_to_recovery"] [data-testid="stall-kpi-value"]');
  await expect(stalls).toHaveText("5 per day");
  await expect(recovery).toHaveText("14 min");

  refreshed = true;
  await kpis.locator('[data-testid="stall-kpis-refresh"]').click();
  await expect(stalls).toHaveText("2 per day");
  await expect(recovery).toHaveText("9 min");
  // The two values are shown as they are: no target beside them.
  await expect(kpis).not.toContainText(/target/i);
  await expect(page.locator('[role="alert"]:not(#__next-route-announcer__), .error-state,[data-testid="plugin-load-notices"]')).toHaveCount(0);
  await step(page, null, "stall-kpis", { description: "stalls per day and time to recovery after Refresh" });
  expect(errors, "opening and refreshing stall KPIs must not log console errors").toEqual([]);
});
