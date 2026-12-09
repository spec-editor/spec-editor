import { expect, type Page } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl } from "./helpers.js";

/**
 * The Atlas root fills the content area to the viewport right edge and keeps that
 * width through drill, back and lens switch; the canvas is the root minus the docked
 * inspector while it is open, and no control is covered.
 *
 * @implements REQ-181
 */
const ROOT = "xpath=ancestor::*[contains(concat(' ',normalize-space(@class),' '),' se-atlas ')][1]";

async function rootGap(page: Page): Promise<number> {
  return page.getByTestId("canvas").locator(ROOT).evaluate((el) => Math.abs(el.getBoundingClientRect().right - window.innerWidth));
}

async function uncovered(page: Page): Promise<string[]> {
  return page.evaluate(() => {
    const bad: string[] = [];
    document.querySelectorAll("#atlas-toolbar-host button, #atlas-toolbar-host input, #atlas-toolbar-host select, .se-atlas .atlas-overlay-row button, .se-atlas .atlas-overlay-row select").forEach((el) => {
      const r = el.getBoundingClientRect();
      if (!r.width || !r.height) return;
      const top = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
      if (!top || !(el === top || el.contains(top) || top.contains(el))) bad.push((el.getAttribute("aria-label") || el.textContent || el.tagName).trim());
    });
    return bad;
  });
}

test("atlas root keeps the viewport right edge and the canvas follows the docked inspector @atlas-root-width", async ({ page }) => {
  test.setTimeout(180_000);
  await page.setViewportSize({ width: 1440, height: 900 });
  await openElementViewByUrl(page, { time: "design", media: "image", view: "atlas" });
  const canvas = page.getByTestId("canvas");
  await expect(canvas).toBeVisible({ timeout: 30_000 });
  await expect.poll(() => rootGap(page)).toBeLessThanOrEqual(1);

  // Drill and back keep the root width.
  const pkg = canvas.locator(".react-flow__node:has(button.uml-open)").first();
  await expect(pkg).toBeVisible({ timeout: 30_000 });
  await pkg.hover();
  await pkg.locator("button.uml-open").click();
  await expect(canvas.locator(".react-flow__node").first()).toBeVisible({ timeout: 30_000 });
  await expect.poll(() => rootGap(page)).toBeLessThanOrEqual(1);
  await page.getByRole("button", { name: "Back" }).click();
  await expect.poll(() => rootGap(page)).toBeLessThanOrEqual(1);

  // Lifecycle lens legend row stays reachable.
  await page.getByRole("button", { name: "Lifecycle status" }).click();
  await expect.poll(() => rootGap(page)).toBeLessThanOrEqual(1);
  expect(await uncovered(page)).toEqual([]);

  // REQ-181 / REQ-403 / WID-109: the resize handle occupies the column gap
  // between the canvas and the docked inspector.
  const inspector = page.getByRole("complementary", { name: "Selection inspector" });
  await canvas.locator(".react-flow__node").first().click();
  await expect(inspector).toBeVisible();
  await expect
    .poll(() => page.evaluate(() => {
      const c = document.querySelector('[data-testid="canvas"]')!.getBoundingClientRect();
      const i = document.querySelector('aside[aria-label="Selection inspector"]')!.getBoundingClientRect();
      const layout = document.querySelector('.se-atlas .host-chrome')!;
      const gap = parseFloat(getComputedStyle(layout).columnGap);
      return Math.abs(c.right + gap - i.left);
    }))
    .toBeLessThanOrEqual(1);
  expect(await uncovered(page)).toEqual([]);
  await expect.poll(() => rootGap(page)).toBeLessThanOrEqual(1);

  // Closed: the canvas is re-measured to the full root width.
  await inspector.getByRole("button", { name: "Close element details" }).click();
  await expect(inspector).toHaveCount(0);
  await expect
    .poll(() => page.evaluate(() => {
      const el = document.querySelector('[data-testid="canvas"]')!;
      const root = el.closest(".se-atlas")!.getBoundingClientRect();
      return Math.abs(el.getBoundingClientRect().right - root.right);
    }))
    .toBeLessThanOrEqual(1);
});
