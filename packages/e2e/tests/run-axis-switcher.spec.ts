import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl } from "./helpers.js";

/**
 * The run axis in the axes switcher lists Dynamic; choosing it sets
 * media=dynamic and shows the event graph.
 *
 * @implements WID-012
 * @implements WID-100
 */
test("run axis lists Dynamic in the switcher @run-axis-offers-dynamic @axes-switcher", async ({ page }) => {
  await openElementViewByUrl(page, { elementId: "MOD-1", time: "design", media: "text", window: "24h" });
  const switcher = page.locator('[data-spec-id="WID-012"]');
  await switcher.locator('[data-testid="axis-time-run"]').click();
  await expect.poll(() => new URL(page.url()).searchParams.get("time")).toBe("run");
  const dynamic = switcher.locator('[data-testid="axis-media-dynamic"]');
  await expect(dynamic).toBeVisible();
  await dynamic.click();
  await expect.poll(() => new URL(page.url()).searchParams.get("media")).toBe("dynamic");
  await expect(dynamic).toHaveAttribute("aria-selected", "true");
  await expect(page.locator('[data-testid="view-event-graph"]')).toBeVisible();
  expect(new URL(page.url()).searchParams.get("time")).toBe("run");
  const graph = page.locator('[data-spec-id="WID-100"]');
  await expect(graph.locator('[data-testid="event-graph-bin"]').first()).toBeVisible();
  // The time-axis ticks name wall-clock hours (fixture events are relative to now), so they are masked.
  await expect(graph).toHaveScreenshot("wid-100-event-graph.png", {
    maxDiffPixelRatio: 0.1,
    mask: [graph.locator('[data-testid="event-graph-axis-x"]')],
  });
});
