import { expect } from "@playwright/test";
import { test } from "./console-guard.js";

/**
 * Self-check of the global console guard: a clean page passes it.
 *
 * @implements REQ-160
 */
test("console guard stays quiet on a clean page @console-guard", async ({ page }) => {
  await page.setContent("<p>clean</p>");
  await expect(page.locator("p")).toBeVisible();
});
