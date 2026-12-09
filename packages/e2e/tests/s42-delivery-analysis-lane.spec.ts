import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { openView } from "./helpers.js";

/**
 * The ANALYSIS lane lists a source with Make a plan only while it has no
 * accepted analysis or a derived element is open.
 *
 * @implements WID-090
 */
test("ANALYSIS lane omits a source whose derived work is delivered @delivery-analysis-lane", async ({ page }) => {
  await openView(page, "board");

  const lane = page.locator('[data-spec-id="WID-084"] [data-testid="delivery-lane-analysis"]');
  await expect(lane).toBeVisible();
  await expect(lane.locator('[data-testid="delivery-row"]', { hasText: "SRC-DELIVERED" })).toHaveCount(0);

  const file = test.info().outputPath("analysis-lane.png");
  await lane.screenshot({ path: file });
  await test.info().attach("analysis-lane", { path: file, contentType: "image/png" });
});
