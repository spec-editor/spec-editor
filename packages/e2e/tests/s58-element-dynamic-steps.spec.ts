import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl, step } from "./helpers.js";

/**
 * S58 — CON-054 under media=dynamic: the right column of a scenario lists its
 * steps in next_step order, each with the lanes it touches under the
 * Interaction link rule (CON-029), and shows no placeholder card.
 *
 * @implements CON-054
 */
test("S58 a scenario's right column lists its steps with their lanes @element-dynamic-steps", async ({ page }) => {
  await openElementViewByUrl(page, { elementId: "DSC-029", time: "design", media: "dynamic" });
  const steps = page.locator('[data-testid="scenario-steps"]');
  await expect(steps).toBeVisible({ timeout: 15_000 });
  const rows = steps.locator('[data-testid="scenario-step"]');
  await expect(rows).toHaveCount(2);
  await expect(rows.first()).toHaveAttribute("data-element-id", "STP-4");
  await expect(rows.nth(1)).toHaveAttribute("data-element-id", "STP-5");
  const lanes = rows.first().locator('[data-testid="scenario-step-lanes"]');
  await expect(lanes).toContainText("UI-1");
  await expect(lanes).toContainText("UI-2");
  await expect(page.locator('[data-testid="lineage-panel"]')).toHaveCount(0);
  await expect(page.locator('[data-testid="dynamic-empty"]')).toHaveCount(0);
  await expect(page.getByText("This combination would show")).toHaveCount(0);
  await step(page, null, "s58-dynamic-steps", { description: "DSC-029, design × dynamic, steps with lanes" });
});
