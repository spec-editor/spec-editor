import AxeBuilder from "@axe-core/playwright";
import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { openView } from "./helpers.js";

/**
 * S44 — aspect treemap colour scale, legend, switch, labels and layout.
 *
 * @implements WID-083, CON-024, CON-025
 */
test("S44 treemap fills, legend, switch, labels and contrast @aspect-treemap", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await openView(page, "overview");
  const root = page.locator('[data-spec-id="WID-083"]');
  await expect(root).toBeVisible({ timeout: 3000 });
  const cells = root.locator('[data-testid="aspect-treemap-cell"]');
  await expect(cells.first()).toBeVisible();

  const fills = () => cells.evaluateAll((els) => els.map((el) => getComputedStyle(el).backgroundColor));
  // Distinct scale classes (health-* / tm-slot-*) must map to distinct computed fills.
  const fillsByClass = () =>
    cells.evaluateAll((els) => {
      const m: Record<string, string> = {};
      for (const el of els) {
        const cls = [...el.classList].find((c) => c.startsWith("health-") || c.startsWith("tm-slot-"));
        if (cls) m[cls] = getComputedStyle(el).backgroundColor;
      }
      return m;
    });
  const expectDistinct = (m: Record<string, string>) =>
    expect(new Set(Object.values(m)).size).toBe(Object.keys(m).length);
  const legend = () => root.locator('[data-testid="aspect-treemap-legend"]').innerText();
  const switchRoot = root.locator('[data-testid="aspect-treemap-color-by"]');
  const buttons = switchRoot.locator("button");

  // The switch is the segmented control, not a native select.
  expect(await root.locator("select").count()).toBe(0);
  expect(await buttons.count()).toBeGreaterThanOrEqual(2);

  // Coverage scale: fills are themed (never the browser default) and the legend names the scale.
  await buttons.nth(0).click();
  const coverageFills = await fills();
  const coverageLegend = await legend();
  for (const f of coverageFills) {
    expect(f).not.toBe("rgba(0, 0, 0, 0)");
    expect(f).not.toBe("rgb(239, 239, 239)");
  }
  expect(coverageLegend.trim().length).toBeGreaterThan(0);
  // No data shares the missing-data fill and adds a dashed outline. Compare
  // their complete appearance so both states must remain distinguishable.
  expectDistinct(await fillsByClass());
  const coverageSwatches = await root
    .locator('[data-testid="aspect-treemap-legend"] .aspect-treemap-swatch')
    .evaluateAll((els) => els.map((el) => {
      const s = getComputedStyle(el);
      return [s.backgroundColor, s.outlineStyle, s.outlineWidth].join("|");
    }));
  expect(new Set(coverageSwatches).size).toBe(coverageSwatches.length);

  // Status scale: the legend changes with the switch.
  await buttons.nth(1).click();
  await expect(buttons.nth(1)).toHaveAttribute("aria-pressed", "true");
  const statusFills = await fills();
  expect(await legend()).not.toBe(coverageLegend);
  for (const f of statusFills) {
    expect(f).not.toBe("rgba(0, 0, 0, 0)");
  }

  // Different status → different fill (the legend lists one swatch per status present).
  const swatches = await root
    .locator('[data-testid="aspect-treemap-legend"] .aspect-treemap-swatch')
    .evaluateAll((els) => els.map((el) => getComputedStyle(el).backgroundColor));
  expect(new Set(swatches).size).toBe(swatches.length);
  expectDistinct(await fillsByClass());

  // No label shows a machine id with an underscore.
  const labels = await root.locator(".aspect-treemap-label").allInnerTexts();
  expect(labels.length).toBeGreaterThan(0);
  for (const l of labels) expect(l).not.toContain("_");

  // No horizontal overflow at 1440x900; the treemap's right edge stays inside the view.
  const overflow = await page.evaluate(() => ({
    scroll: document.documentElement.scrollWidth,
    client: document.documentElement.clientWidth,
  }));
  expect(overflow.scroll).toBeLessThanOrEqual(overflow.client);
  const box = await root.boundingBox();
  expect(box!.x + box!.width).toBeLessThanOrEqual(1440);

  // axe: zero colour-contrast violations in the treemap, in both colour modes.
  for (const idx of [0, 1]) {
    await buttons.nth(idx).click();
    const results = await new AxeBuilder({ page })
      .include('[data-spec-id="WID-083"]')
      .withRules(["color-contrast"])
      .analyze();
    expect(results.violations.filter((v) => v.id === "color-contrast")).toEqual([]);
  }
});
