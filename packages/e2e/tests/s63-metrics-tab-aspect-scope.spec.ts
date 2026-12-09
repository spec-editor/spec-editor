import { expect, type Page } from "@playwright/test";
import { test } from "./console-guard.js";
import { openView, uiLabel } from "./helpers.js";

/**
 * S63 — the Metrics tab follows the selected aspect: its heading names the
 * aspect and Total elements equals the dashboard's Total column; with nothing
 * selected it shows the whole model.
 *
 * @implements CON-053
 */
const ASPECT = "modules";

async function openMetrics(page: Page): Promise<void> {
  await page.locator('[data-spec-id="WID-008"] button', { hasText: /^Metrics$/ }).click();
}

const totalElements = (page: Page) => page.getByRole("button", { name: /^Total Elements \d+$/ });

test("S63 Metrics tab scoped to the aspect @metrics-tab-aspect-scope", async ({ page }) => {
  await openView(page, "diagram");
  const model = page.locator('[data-spec-id="CON-033"]');
  await expect(model).toBeVisible();
  const totals = (await model.locator('[data-testid="aspect-total"]').allTextContents()).map(Number);
  const modelTotal = totals.reduce((a, b) => a + b, 0);

  // Nothing selected: the whole model.
  await openMetrics(page);
  await expect(page.locator('[data-testid="metrics-heading"]')).toHaveText(uiLabel("metricsHeadingModel"));
  await expect(totalElements(page)).toHaveAttribute("aria-label", `Total Elements ${modelTotal}`);

  // An aspect selected: its name in the heading, its Total column in the card.
  await page.locator(`[data-spec-id="WID-014"] [data-testid="tree-aspect-${ASPECT}"]`).click();
  const dash = page.locator('[data-spec-id="CON-032"]');
  await expect(dash).toBeVisible();
  const aspectTotal = (await dash.locator('[data-testid="aspect-total"]').textContent())?.trim();
  if (!(await page.locator('[data-testid="metrics-heading"]').isVisible())) await openMetrics(page);
  await expect(page.locator('[data-testid="metrics-heading"]')).toHaveText(
    uiLabel("metricsHeadingAspect").replace("{aspect}", ASPECT),
  );
  await expect(totalElements(page)).toHaveAttribute("aria-label", `Total Elements ${aspectTotal}`);
});
