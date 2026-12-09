import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { openView, step } from "./helpers.js";

/**
 * S39 — aspect treemap (WID-083).
 *
 * @implements WID-083
 */
test("S39 the aspect treemap renders and zooms @aspect-treemap", async ({ page }) => {
  await openView(page, "overview");
  const root = page.locator('[data-spec-id="WID-083"]');
  await expect(root).toBeVisible({ timeout: 3000 });
  const cells = root.locator('[data-testid="aspect-treemap-cell"]');
  expect(await cells.count()).toBeGreaterThan(0);
  await step(page, null, "aspect-treemap", { description: "aspect treemap" });
  await cells.first().click();
  await expect(root.locator('[data-testid="aspect-treemap-breadcrumbs"] button').first()).toBeVisible();
});
