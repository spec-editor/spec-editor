import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl, step } from "./helpers.js";

/**
 * Run × dynamic: the event graph shows bins per level with a legend from one
 * summarize_runtime call per window, and a bin click opens run × text.
 *
 * @implements WID-100
 */
test("event graph shows bins per level from one aggregate call @event-graph-bins", async ({ page }) => {
  let calls = 0;
  await page.route("**/mcp", async (route) => {
    const body = route.request().postDataJSON?.() as { params?: { name?: string } } | undefined;
    if (body?.params?.name === "summarize_runtime") calls += 1;
    await route.fallback();
  });
  // MOD-1 holds the fixture's stored operation events; the whole system also
  // counts the events the stand itself writes during the run, which vary.
  await openElementViewByUrl(page, { elementId: "MOD-1", time: "run", media: "dynamic", window: "24h", viewTestId: "view-event-graph" });
  const graph = page.locator('[data-spec-id="WID-100"]');
  await expect(graph.locator('[data-testid="event-graph-bin"]').first()).toBeVisible();
  await expect(graph.locator('[data-testid="event-graph-legend"] li').first()).toBeVisible();
  expect(calls).toBe(1);
  await step(page, null, "wid-100-event-graph", { description: "run × dynamic, 24h" });
  await expect(graph).toHaveScreenshot("wid-100-event-graph.png", { maxDiffPixelRatio: 0.1 });
  await graph.locator('[data-testid="event-graph-bin"]').first().click();
  await expect(page).toHaveURL(/time=run/);
  await expect(page).toHaveURL(/media=text/);
});

/**
 * @implements WID-100
 */
test("event graph has time and count axes with ticks and a hover tooltip @event-graph-axes", async ({ page }) => {
  await openElementViewByUrl(page, { elementId: "MOD-1", time: "run", media: "dynamic", window: "24h", viewTestId: "view-event-graph" });
  const graph = page.locator('[data-spec-id="WID-100"]');
  const bin = graph.locator('[data-testid="event-graph-bin"]').first();
  await expect(bin).toBeVisible();
  await expect(graph.getByTestId("event-graph-axis-x")).toBeVisible();
  await expect(graph.getByTestId("event-graph-axis-y")).toBeVisible();
  expect(await graph.getByTestId("event-graph-tick-x").count()).toBeGreaterThan(0);
  expect(await graph.getByTestId("event-graph-tick-y").count()).toBeGreaterThan(1);
  await bin.hover();
  const tip = graph.getByTestId("event-graph-tooltip");
  await expect(tip).toBeVisible();
  await expect(tip).toContainText(/\d{2}\.\d{2} \d{2}:\d{2}/);
  await expect(tip.getByTestId("event-graph-tooltip-level").first()).toBeVisible();
  await step(page, null, "wid-100-event-graph-axes", { description: "axes and hover tooltip" });
});

/**
 * @implements WID-012
 * @implements WID-100
 * @implements COM-1492 — the graph is the run × dynamic default and shows bins or «no events in this window».
 */
test("run axis offers Dynamic and opens the event graph, address keeps media=dynamic @run-dynamic-axis @axes-switcher", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await openElementViewByUrl(page, { time: "run", media: "dynamic", window: "24h", viewTestId: "view-event-graph" });
  await expect(page.locator('[data-spec-id="WID-012"]')).toBeVisible();
  const graph = page.locator('[data-spec-id="WID-100"]');
  await expect(graph).toBeVisible();
  await expect(
    graph.locator('[data-testid="event-graph-bin"]').first().or(graph.getByTestId("event-graph-empty")),
  ).toBeVisible();
  if (await graph.getByTestId("event-graph-empty").isVisible()) {
    await expect(graph.getByTestId("event-graph-empty")).toHaveText("no events in this window");
  }
  await expect(page).toHaveURL(/time=run/);
  await expect(page).toHaveURL(/media=dynamic/);
  await expect(page).toHaveURL(/window=24h/);
});

/**
 * @implements WID-100
 * @implements CON-046
 */
test("zoom reloads bins and a bin click opens the log @event-graph-navigation", async ({ page }) => {
  await openElementViewByUrl(page, { time: "run", media: "dynamic", window: "24h", viewTestId: "view-event-graph" });
  const aggregate = page.waitForRequest((r) => r.postData()?.includes("summarize_runtime") ?? false);
  await page.locator('[data-testid="event-graph-zoom-in"]').click();
  await aggregate;
  await expect(page.locator('[data-testid="event-graph-window"]')).toHaveText("12h");
  await page.locator('[data-spec-id="WID-100"] [data-testid="event-graph-bin"]').first().click();
  await expect(page).toHaveURL(/time=run/);
  await expect(page).toHaveURL(/media=text/);
});

/**
 * @implements CON-046
 */
test("range selection zooms with one aggregate call and a bin click opens the log at its time @event-graph-navigation", async ({ page }) => {
  await openElementViewByUrl(page, { time: "run", media: "dynamic", window: "24h", viewTestId: "view-event-graph" });
  const bins = page.locator('[data-spec-id="WID-100"] [data-testid="event-graph-bin"]');
  await expect(bins.first()).toBeVisible();
  const last = (await bins.count()) - 1;
  if (last > 0) {
    const aggregate = page.waitForResponse((r) => r.request().postData()?.includes("summarize_runtime") ?? false);
    await bins.first().hover();
    await page.mouse.down();
    await bins.nth(last).hover();
    await page.mouse.up();
    await aggregate;
    // The zoomed bins replace the old ones only after the response is rendered.
    await expect(page.getByTestId("event-graph-loading")).toHaveCount(0);
    await expect(bins.first()).toBeVisible();
  }
  const bin = bins.first();
  const start = await bin.getAttribute("data-bin-start");
  await bin.click();
  await expect(page).toHaveURL(/media=text/);
  await expect(page).toHaveURL(new RegExp(`at=${encodeURIComponent(start!).replace(/\./g, "\\.")}`));
});
