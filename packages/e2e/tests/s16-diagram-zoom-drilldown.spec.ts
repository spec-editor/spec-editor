import { expect, test } from "@playwright/test";
import { openView, step } from "./helpers.js";

/**
 * S16 — Diagram: zoom, click -> details, drill-down (task 9.1/9.3).
 *
 * Given: the `modules` aspect's only element is `MOD-1`.
 * When: open the `modules` aspect diagram; press "+" twice, then "Fit";
 *   click `MOD-1`'s node; double click it; press "↑ Up".
 * Then: the zoom readout changes on "+" and reads a percentage after
 *   "Fit"; a single click opens the Element Detail panel for `MOD-1`; a
 *   double click adds a `MOD-1` breadcrumb with an "↑ Up" button; "↑ Up"
 *   removes it, returning to the aspect root.
 */
test("S16 diagram: zoom, click -> details, drill-down", async ({ page }) => {
  await openView(page, "diagram");

  // The sidebar is open by default, so the aspect chips are hidden (owner
  // decision 2026-09-20 #1) — the "modules" aspect's own tree header does
  // the same thing.
  const modulesHeader = page.locator('[data-testid="tree-aspect-modules"]');
  await modulesHeader.waitFor({ state: "visible", timeout: 15_000 });
  await modulesHeader.click();
  await page.locator(".diagram-viewport svg").waitFor({ state: "visible", timeout: 15_000 });
  // Let the initial "fit on first render" settle before reading the zoom
  // readout as a baseline.
  await page.waitForTimeout(400);
  await step(page, null, "Modules diagram rendered");

  // ── "+" x2 changes the zoom label; "Fit" reads a percentage ───────────
  // `modules` has a single small node, so "fit" can already land at
  // `MAX_SCALE` (600%, see `diagram/viewport.ts`) — leave headroom first
  // so "+" is guaranteed to move the readout, same way a person would
  // zoom out before zooming in further.
  const transformEl = page.locator(".diagram-transform");
  const parseScale = (style: string): number => {
    const m = style.match(/scale\(([\d.]+)\)/);
    return m ? parseFloat(m[1]) : 1;
  };
  const scaleAtFit = parseScale(await transformEl.evaluate((el) => (el as HTMLElement).style.transform));
  if (scaleAtFit > 5.9) {
    await page.locator(".diagram-toolbar button", { hasText: "−" }).first().click({ force: true });
    await page.waitForTimeout(150);
  }

  const zoomReadout = page.locator(".diagram-toolbar-zoom");
  const zoomBefore = (await zoomReadout.innerText()).trim();

  await page.locator(".diagram-toolbar button", { hasText: "+" }).click({ force: true });
  await page.waitForTimeout(150);
  await page.locator(".diagram-toolbar button", { hasText: "+" }).click({ force: true });
  await page.waitForTimeout(150);
  const zoomAfterPlus = (await zoomReadout.innerText()).trim();
  expect(zoomAfterPlus, "expected '+' x2 to change the zoom label").not.toBe(zoomBefore);
  await step(page, null, `Zoomed in: ${zoomBefore} -> ${zoomAfterPlus}`);

  await page.locator(".diagram-toolbar button", { hasText: "Fit" }).click({ force: true });
  await page.waitForTimeout(200);
  await expect(zoomReadout).toHaveText(/%$/);
  await step(page, null, "Fit to window");

  // ── Single click on MOD-1's node opens the Element Detail panel ──────
  const modNode = page.locator('.diagram-viewport svg g[id*="MOD_1"]');
  await modNode.first().waitFor({ state: "visible", timeout: 10_000 });
  await modNode.first().click({ force: true });

  const detailId = page.locator(".panel-right .detail-id");
  await detailId.waitFor({ state: "visible", timeout: 10_000 });
  await expect(detailId).toHaveText("MOD-1");
  await step(page, null, "Click on MOD-1: Element Detail panel opened");

  // Re-fit now the right panel narrowed the viewport, so the double click
  // below reliably lands on the same node (mirrors
  // tests/test_e2e_diagram.py's own comment at the same spot).
  await page.locator(".diagram-toolbar button", { hasText: "Fit" }).click({ force: true });
  await page.waitForTimeout(200);

  // ── Double click drills down: breadcrumb + "↑ Up" ─────────────────────
  await modNode.first().dblclick({ force: true });
  await page.waitForTimeout(500);

  const breadcrumbs = page.locator(".diagram-breadcrumbs");
  await breadcrumbs.waitFor({ state: "visible", timeout: 10_000 });
  await expect(breadcrumbs).toContainText("MOD-1");
  const upButton = page.locator(".diagram-breadcrumb-up");
  await expect(upButton).toBeVisible();
  await expect(upButton).toHaveText("↑ Up");
  await step(page, null, "Double click: breadcrumb MOD-1 + Up button");

  // ── "↑ Up" returns to the aspect root ──────────────────────────────────
  await upButton.click();
  await page.waitForTimeout(300);
  await expect(page.locator(".diagram-breadcrumb--current")).toHaveText("modules");
  await expect(page.locator(".diagram-breadcrumb-up")).toHaveCount(0);
  await step(page, null, "Up: back to the modules aspect");
});
