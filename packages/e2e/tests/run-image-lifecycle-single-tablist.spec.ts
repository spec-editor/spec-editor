import { expect, type Page } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl } from "./helpers.js";

/**
 * SRC-BUG-409: on `?time=run&media=image&view=lifecycle` the axis matrix
 * (WID-012) owns every `role=tablist`; the run-image container adds no inner
 * Trace/Interaction group. The count is taken inside that container, not
 * page-wide, because the matrix itself has one tablist per axis.
 * and the Lifecycle body leaves «Loading elements…» within the LoadingState
 * budget (10 s): it ends in the trace map, an empty state or a timeout error.
 *
 * @implements WID-099
 * @implements WID-012
 * @implements SCR-009
 * @implements CON-020
 */
const LOADING_BUDGET_MS = 10_000;
const INNER_TABLIST = '[role="tablist"]:not([data-spec-id="WID-012"] *)';

async function expectNoInnerTablist(page: Page): Promise<void> {
  await expect(page.locator('[data-spec-id="WID-012"] [role="tablist"]').first()).toBeVisible();
  await expect(page.getByTestId("view-run-image").locator(INNER_TABLIST)).toHaveCount(0);
}

test.use({ viewport: { width: 1440, height: 900 } });

test("run × image lifecycle has no tablist inside the run-image container @run-image-single-tablist", async ({ page }) => {
  await openElementViewByUrl(page, { time: "run", media: "image", view: "lifecycle" });
  await expectNoInnerTablist(page);
  await expect(page.locator('[data-testid="run-image-tab-trace"]')).toHaveCount(0);
  await expect(page.locator('[data-testid="run-image-tab-interaction"]')).toHaveCount(0);
  await page.screenshot({ path: test.info().outputPath("lifecycle-1440x900.png") });
});

test("run × image lifecycle resolves within the loading budget @run-image-lifecycle-resolves", async ({ page }) => {
  await openElementViewByUrl(page, { time: "run", media: "image", view: "lifecycle" });
  await expect(page.getByText("Loading elements…")).toHaveCount(0, { timeout: LOADING_BUDGET_MS });
  await expectNoInnerTablist(page);
});
