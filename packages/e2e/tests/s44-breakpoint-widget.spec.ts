import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl, step } from "./helpers.js";

/**
 * S44 — the breakpoint widget is floating, not an app-bar action: at 1440×900
 * it sits in the bottom-right corner, collapsed to a round icon button and
 * expanded (label «Breakpoint») on hover; the app bar has no breakpoint button.
 *
 * @implements WID-022
 * @implements CON-080
 */
test.use({ viewport: { width: 1440, height: 900 } });

test("S44 breakpoint widget: collapsed and expanded in the bottom-right corner @breakpoint-widget", async ({ page }) => {
  await openElementViewByUrl(page, { elementId: "MOD-1", time: "design", media: "text" });

  const widget = page.locator('[data-testid="breakpoint-button"]');
  await expect(widget).toBeVisible();
  await expect(page.locator('.appbar-actions [data-testid="breakpoint-button"]')).toHaveCount(0);

  const inBottomRight = async () => {
    const box = await widget.boundingBox();
    expect(box, "widget has a box").not.toBeNull();
    expect(box!.x + box!.width / 2).toBeGreaterThan(720);
    expect(box!.y + box!.height / 2).toBeGreaterThan(450);
    return box!;
  };

  // Collapsed: 44×44 icon only.
  await page.mouse.move(10, 10);
  await expect(widget).toHaveAttribute("data-state", "collapsed");
  const collapsed = await inBottomRight();
  expect(Math.round(collapsed.width)).toBe(44);
  expect(Math.round(collapsed.height)).toBe(44);
  await expect(page.locator('[data-testid="breakpoint-button-label"]')).toHaveCount(0);
  await step(page, null, "breakpoint-widget-collapsed", { description: "WID-022 collapsed widget, bottom-right, 1440×900" });

  // Expanded on hover: label shown, wider.
  await widget.hover();
  await expect(widget).toHaveAttribute("data-state", "expanded");
  await expect(page.locator('[data-testid="breakpoint-button-label"]')).toHaveText("Breakpoint");
  const expanded = await inBottomRight();
  expect(expanded.width).toBeGreaterThan(collapsed.width);
  await step(page, null, "breakpoint-widget-expanded", { description: "WID-022 expanded widget, bottom-right, 1440×900" });
});
