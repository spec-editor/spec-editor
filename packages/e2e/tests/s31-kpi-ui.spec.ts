import { expect, type Route } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl, step } from "./helpers.js";

/**
 * KPI list of the metrics aspect dashboard, the KPI element card and the
 * Run × Dynamic history plot, all reading a faked `kpi_values` projection.
 *
 * @implements COM-1159
 * @implements COM-1160
 */
const day = (i: number) => new Date(Date.UTC(2026, 8, 1 + i, 12)).toISOString();
const KPI_VALUES = {
  "KPI-901": { value: 7.4, deviation: false, target: 8, direction: "min", tolerance: 10, unit: "USD", history: Array.from({ length: 30 }, (_, i) => ({ day: day(i).slice(0, 10), value: 7 + (i % 3) * 0.2 })) },
  "KPI-902": { value: 42.9, deviation: true, target: 70, direction: "max", tolerance: 10, unit: "%", history: Array.from({ length: 30 }, (_, i) => ({ day: day(i).slice(0, 10), value: 40 + i * 0.1 })) },
};
// The faked KPIs are not elements of the e2e project, so the card's own
// `load_card` aggregate of the opened one is faked alongside the projection.
const KPI_CARD = {
  available: true,
  element_id: "KPI-901",
  title: "Cost per confirmed task",
  status: "confirmed",
  aspect: "metrics",
  element_type: "kpi",
  content: "Spend of the last 24h divided by the tasks confirmed in it.",
  attributes: { formula: "sum(cost_usd) / count(task_confirmed)", window: "24h", unit: "USD", target: 8, direction: "min", tolerance: 10 },
  relationships: {},
};

test("KPI list and card show value vs target, deviating differs in colour @kpi-ui", async ({ page }) => {
  await page.route("**/mcp", async (route: Route) => {
    let body: { id?: number; params?: { name?: string; arguments?: Record<string, unknown> } } | undefined;
    try {
      body = route.request().postDataJSON();
    } catch {
      body = undefined;
    }
    const args = body?.params?.arguments;
    let payload: object;
    if (body?.params?.name === "kpi_values") {
      payload = { kpi_values: KPI_VALUES };
    } else if (body?.params?.name === "load_card" && args?.element_id === "KPI-901") {
      payload = KPI_CARD;
    } else {
      return route.fallback();
    }
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ jsonrpc: "2.0", id: body.id, result: { content: [{ type: "text", text: JSON.stringify(payload) }] } }),
    });
  });
  await page.addInitScript(() => localStorage.setItem("specEditor.diagramAspect", "metrics"));
  await openElementViewByUrl(page, { time: "design", media: "text", viewTestId: "aspect-dashboard" });

  const list = page.locator('[data-testid="kpi-list"]');
  await expect(list.locator('[data-testid="kpi-list-row"]')).toHaveCount(2);
  await expect(list.locator('[data-kpi-id="KPI-901"]')).toHaveAttribute("data-status", "ok");
  await expect(list.locator('[data-kpi-id="KPI-902"]')).toHaveAttribute("data-status", "deviating");
  await step(page, null, "kpi-list");

  await list.locator('[data-kpi-id="KPI-901"] button').click();
  await expect(page.locator('[data-testid="kpi-card"]')).toBeVisible();
  await expect(page.locator('[data-testid="kpi-card-value"]')).toContainText("8");
  await step(page, null, "kpi-card");
});
