import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { openView, step } from "./helpers.js";

/**
 * S47 — New element form opens without a methodology loading screen (CON-021).
 *
 * When: open the Diagram view on a cold page and click "＋ New element";
 * Then: the title field is visible within 300 ms and the text
 *   "Loading methodology" never appears.
 */
test("New element: form skeleton shows at once, no methodology loading screen", async ({ page }) => {
  await openView(page, "diagram");
  const button = page.getByRole("button", { name: /New element/ }).first();
  await expect(button).toBeVisible();

  await button.click();
  await expect(page.locator('[data-testid="edit-form-title"]')).toBeVisible({ timeout: 300 });
  await expect(page.getByText("Loading methodology")).toHaveCount(0);
  await step(page, null, "New element form opened");
});
