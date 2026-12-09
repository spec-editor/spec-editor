import { expect, type Locator, type Page } from "@playwright/test";
import { test } from "./console-guard.js";
import { openView, uiLabel } from "./helpers.js";

/**
 * S62 — the Reviewed, Errors and Warnings headers and the heat-map title
 * explain their figure in one catalogue sentence (REQ-072) on hover and on
 * keyboard focus; Esc closes it.
 *
 * @implements CON-052
 * @implements REQ-072
 */
const TIPS: { name: string; key: string; target: (page: Page) => Locator }[] = [
  { name: "Reviewed", key: "dashReviewedTip", target: (p) => p.locator("th", { hasText: /^Reviewed ⓘ$/ }) },
  { name: "Errors", key: "dashErrorsTip", target: (p) => p.locator("th", { hasText: /^Errors$/ }) },
  { name: "Warnings", key: "dashWarningsTip", target: (p) => p.locator("th", { hasText: /^Warnings$/ }) },
  { name: "heat-map title", key: "heatMapTip", target: (p) => p.locator('[data-testid="coverage-heatmap-title"]') },
];

test("S62 header and heat-map tooltips on hover, focus and Esc @dashboard-header-tooltips", async ({ page }) => {
  await openView(page, "diagram");
  await expect(page.locator('[data-spec-id="CON-033"]')).toBeVisible();
  const tooltip = page.getByRole("tooltip");

  for (const { name, key, target } of TIPS) {
    const text = uiLabel(key);
    expect(text.match(/[.!?](\s|$)/g), `${name}: one sentence`).toHaveLength(1);
    const el = target(page).first();
    await expect(el, name).toBeVisible();

    await el.hover();
    await expect(tooltip, `${name} on hover`).toHaveText(text);
    await page.keyboard.press("Escape");
    await expect(tooltip, `${name} Esc after hover`).toHaveCount(0);
    await page.mouse.move(0, 0);

    await el.focus();
    await expect(tooltip, `${name} on focus`).toHaveText(text);
    await page.keyboard.press("Escape");
    await expect(tooltip, `${name} Esc after focus`).toHaveCount(0);
    await el.blur();
  }
});
