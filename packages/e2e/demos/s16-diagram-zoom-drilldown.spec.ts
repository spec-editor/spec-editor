import { expect, test } from "@playwright/test";
import { Film } from "@spec-editor/e2e-kit";
import { openView } from "../tests/helpers.js";
import { attachFilm, filmOptions } from "./demo-helpers.js";

/**
 * Demo "Diagram: zoom, click -> details, drill-down" — see SCENARIOS.md
 * (S16). The same walkthrough as `tests/s16-diagram-zoom-drilldown.spec.ts`,
 * just with captions and filmed.
 */
test.use({ colorScheme: "dark" });

function parseScale(style: string): number {
  const m = style.match(/scale\(([\d.]+)\)/);
  return m ? parseFloat(m[1]) : 1;
}

test("demo: S16 — diagram: zoom, click → details, drill-down", async ({ page }) => {
  const film = await Film.start(page, filmOptions("s16-diagram-zoom-drilldown"));

  await openView(page, "diagram");
  // The sidebar is open by default, so the aspect chips are hidden (owner
  // decision 2026-09-20 #1) — the "modules" aspect's own tree header does
  // the same thing.
  const modulesHeader = page.locator('[data-testid="tree-aspect-modules"]');
  await modulesHeader.waitFor({ state: "visible", timeout: 15_000 });
  await modulesHeader.click();
  await page.locator(".diagram-viewport svg").waitFor({ state: "visible", timeout: 15_000 });
  await page.waitForTimeout(400);

  // ── Chapter 1: "Zoom and Fit" ─────────────────────────────────────────────
  await film.chapter("Zoom and Fit", { description: "diagram toolbar: −, +, Fit, 100%" });

  const transformEl = page.locator(".diagram-transform");
  const scaleAtFit = parseScale(await transformEl.evaluate((el) => (el as HTMLElement).style.transform));
  if (scaleAtFit > 5.9) {
    await page.locator(".diagram-toolbar button", { hasText: "−" }).first().click({ force: true });
    await page.waitForTimeout(300);
  }

  const zoomReadout = page.locator(".diagram-toolbar-zoom");
  await page.locator(".diagram-toolbar button", { hasText: "+" }).click({ force: true });
  await page.waitForTimeout(350);
  await page.locator(".diagram-toolbar button", { hasText: "+" }).click({ force: true });
  await page.waitForTimeout(500);
  film.poster();

  await page.locator(".diagram-toolbar button", { hasText: "Fit" }).click({ force: true });
  await page.waitForTimeout(400);
  await expect(zoomReadout).toHaveText(/%$/);
  await page.waitForTimeout(500);

  // ── Chapter 2: "Click -> details" ──────────────────────────────────────────
  await film.chapter("Click → element details");
  const modNode = page.locator('.diagram-viewport svg g[id*="MOD_1"]');
  await modNode.first().waitFor({ state: "visible", timeout: 10_000 });
  await modNode.first().hover();
  await page.waitForTimeout(300);
  await modNode.first().click({ force: true });

  const detailId = page.locator(".panel-right .detail-id");
  await detailId.waitFor({ state: "visible", timeout: 10_000 });
  await expect(detailId).toHaveText("MOD-1");
  await page.waitForTimeout(900);

  await page.locator(".diagram-toolbar button", { hasText: "Fit" }).click({ force: true });
  await page.waitForTimeout(300);

  // ── Chapter 3: "Drill-down and Up" ────────────────────────────────────────
  await film.chapter("Drill-down and \"↑ Up\"");
  await modNode.first().dblclick({ force: true });
  await page.waitForTimeout(600);

  const breadcrumbs = page.locator(".diagram-breadcrumbs");
  await breadcrumbs.waitFor({ state: "visible", timeout: 10_000 });
  await expect(breadcrumbs).toContainText("MOD-1");
  await page.waitForTimeout(800);

  const upButton = page.locator(".diagram-breadcrumb-up");
  await upButton.hover();
  await page.waitForTimeout(300);
  await upButton.click();
  await page.waitForTimeout(400);
  await expect(page.locator(".diagram-breadcrumb--current")).toHaveText("modules");
  await page.waitForTimeout(700);

  await film.overlay(
    `<div style="position:fixed;left:50%;bottom:56px;transform:translateX(-50%);padding:14px 26px;
       border-radius:999px;background:rgba(12,14,22,.92);color:#fff;
       font:500 24px/1 -apple-system,Segoe UI,Roboto,sans-serif">
       spec-editor 1.4 · S16</div>`,
    { hold: 2200 },
  );

  const result = await film.stop();
  await attachFilm(result);
  expect(result.seconds).toBeGreaterThan(2);
});
