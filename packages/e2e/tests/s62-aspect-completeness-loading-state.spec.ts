import { expect, type Page } from "@playwright/test";
import { test } from "./console-guard.js";
import { openView } from "./helpers.js";

/**
 * S62 — the dashboard's completeness cell (CON-060): a skeleton, never a
 * number, until the value has arrived; — with the «no verify records»
 * tooltip when the aspect has no verify record.
 *
 * The one aggregate read (`run_metrics`, CON-032) is delayed; the fixture's
 * `modules` aspect has no verify records.
 *
 * @implements CON-060
 */

/** Delays the `run_metrics` answer by `delayMs`; every other call goes through. */
async function delayMetrics(page: Page, delayMs: number): Promise<void> {
  await page.route("**/mcp", async (route) => {
    let body: { params?: { name?: string } } | undefined;
    try {
      body = route.request().postDataJSON();
    } catch {
      body = undefined;
    }
    if (body?.params?.name !== "run_metrics") return route.continue();
    await new Promise((r) => setTimeout(r, delayMs));
    await route.continue();
  });
}

test("S62 completeness loading skeleton and no-data dash @aspect-completeness-loading-state", async ({ page }) => {
  await delayMetrics(page, 2_000);
  await openView(page, "diagram");
  await page.locator('[data-spec-id="WID-014"] [data-testid="tree-aspect-modules"]').click();
  const cell = page.locator('[data-spec-id="CON-032"] [data-testid="aspect-verified-design"]');

  // While the read is delayed: a skeleton, never 0 % or any other number.
  await expect(cell.locator('[data-testid="aspect-verified-design-skeleton"]')).toBeVisible();
  await expect(cell).not.toHaveText(/\d/);

  // No verify records: a dash with the «no verify records» tooltip.
  await expect(cell.locator('[data-testid="aspect-verified-design-skeleton"]')).toHaveCount(0, { timeout: 10_000 });
  await expect(cell).toHaveText("—");
  await expect(cell).toHaveAttribute("data-tip", /^no verify records$/i);
  await cell.focus();
  await expect(cell).toBeFocused();
});
