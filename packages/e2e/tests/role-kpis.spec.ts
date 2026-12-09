import { expect, type Page, type Route } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl, step } from "./helpers.js";

/**
 * Agents timeline lane headers show each role's KPIs from a faked `kpi_values`
 * projection: value, target, trend, the history link, the empty state of a role
 * without a value, and the KPI change after an experiment variant. Light and
 * dark screenshots are saved.
 *
 * @implements WID-160
 */
const day = (i: number) => new Date(Date.UTC(2026, 8, 1 + i, 12)).toISOString().slice(0, 10);
const history = Array.from({ length: 10 }, (_, i) => ({ day: day(i), value: 10 - i * 0.5 }));

function kpiValues(role: string) {
  return {
    "KPI-801": { value: 5.5, deviation: false, target: 6, direction: "min", unit: "USD", owner_role: role, trend: "down", variant: { id: "EXP-801", since: day(5) }, history },
  };
}

async function openAgents(page: Page): Promise<void> {
  await openElementViewByUrl(page, { time: "design", media: "dynamic", window: "8w" });
  const tab = page.getByRole("tab", { name: "Agents" }).or(page.getByRole("button", { name: "Agents" }));
  await tab.first().click();
  await expect(page.locator(".timeline-lane-row[data-lane-kind]").first()).toBeVisible({ timeout: 15_000 });
}

test("lane headers show role KPIs, empty state and the change after a variant @role-kpis", async ({ page }) => {
  let withKpis = "";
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
      body: JSON.stringify({ jsonrpc: "2.0", id: body.id, result: { content: [{ type: "text", text: JSON.stringify({ kpi_values: kpiValues(withKpis) }) }] } }),
    });
  });

  await page.setViewportSize({ width: 1440, height: 900 });
  await openAgents(page);
  const roleLanes = page.locator('.timeline-lane-row[data-lane-kind="agent-session"]');
  const keys = await roleLanes.evaluateAll((els) => els.map((e) => e.getAttribute("data-lane-key") ?? ""));
  expect(keys.length).toBeGreaterThan(0);
  withKpis = keys[0];
  await page.reload();
  await openAgents(page);

  const lane = page.locator(`.timeline-lane-row[data-lane-key="${withKpis}"]`).first();
  const kpi = lane.getByTestId("role-kpi");
  await expect(kpi).toHaveCount(1);
  await expect(kpi.getByTestId("role-kpi-value")).toHaveText("5.5");
  await expect(kpi.getByTestId("role-kpi-target")).toHaveText("6");
  await expect(kpi.getByTestId("role-kpi-trend")).toHaveAttribute("data-trend", "down");
  await expect(kpi.getByTestId("role-kpi-variant")).toContainText("EXP-801: 8 → 5.5");
  if (keys.length > 1) {
    await expect(page.locator(`.timeline-lane-row[data-lane-key="${keys[1]}"]`).first().getByTestId("role-kpis-empty")).toBeVisible();
  }

  for (const scheme of ["light", "dark"] as const) {
    await page.emulateMedia({ colorScheme: scheme });
    await step(page, null, `role-kpis-${scheme}`);
  }

  await kpi.getByTestId("role-kpi-link").click();
  await expect(page).toHaveURL(/element=KPI-801/);
  await expect(page).toHaveURL(/time=run/);
  await expect(page.getByTestId("kpi-history-plot")).toBeVisible({ timeout: 15_000 });
});

/**
 * A role without a KPI value shows the explicit empty state in its lane
 * header; no console error or error toast.
 *
 * @implements WID-160
 */
test("a role without a KPI value shows the empty state in its lane header @role-kpis-empty", async ({ page }) => {
  const errors: string[] = [];
  page.on("console", (m) => { if (m.type() === "error") errors.push(m.text()); });
  page.on("pageerror", (e) => errors.push(e.message));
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
      body: JSON.stringify({ jsonrpc: "2.0", id: body.id, result: { content: [{ type: "text", text: JSON.stringify({ kpi_values: kpiValues("no-such-role") }) }] } }),
    });
  });

  await page.setViewportSize({ width: 1440, height: 900 });
  await openAgents(page);
  const lane = page.locator('.timeline-lane-row[data-lane-kind="agent-session"]').first();
  await expect(lane).toBeVisible();
  const empty = lane.getByTestId("role-kpis-empty");
  await expect(empty).toBeVisible({ timeout: 15_000 });
  await expect(empty).toHaveText("no KPI value");
  await expect(empty).toHaveAttribute("data-spec-id", "WID-160");
  await expect(lane.getByTestId("role-kpi")).toHaveCount(0);

  const toasts = await page.locator('[role="alert"]:not(#__next-route-announcer__), .toast-error, [data-testid*="toast"]').allInnerTexts();
  expect([...errors, ...toasts], "no console error or error toast").toEqual([]);
});
