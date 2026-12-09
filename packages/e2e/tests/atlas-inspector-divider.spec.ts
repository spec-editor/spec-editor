import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl } from "./helpers.js";

/**
 * Atlas inspector header is one compact row: no INSPECTOR label, no divider, a 24-28px close button.
 *
 * @implements REQ-209
 */
test("Inspector header is one compact row @atlas-inspector-header", async ({ page }) => {
  test.setTimeout(180_000);
  await page.setViewportSize({ width: 1440, height: 900 });
  await openElementViewByUrl(page, { time: "design", media: "image", view: "atlas" });
  await expect(page.getByTestId("canvas")).toBeVisible({ timeout: 30_000 });
  const inspector = page.getByRole("complementary", { name: "Selection inspector" });
  await expect(inspector).toBeVisible();
  await expect(inspector.getByText("INSPECTOR", { exact: true })).toHaveCount(0);
  const result = await inspector.evaluate((root) => {
    const heading = root.querySelector(".panel-heading") as HTMLElement;
    const close = heading.querySelector(".panel-close") as HTMLElement;
    const box = close.getBoundingClientRect();
    return { border: parseFloat(getComputedStyle(heading).borderBottomWidth), width: box.width, height: box.height, inRow: heading.getBoundingClientRect().height };
  });
  expect(result.border).toBe(0);
  expect(result.width).toBeGreaterThanOrEqual(24);
  expect(result.width).toBeLessThanOrEqual(28);
  expect(result.height).toBeLessThanOrEqual(28);
  const path = test.info().outputPath("inspector-divider.png");
  await page.screenshot({ path, fullPage: true });
  await test.info().attach("inspector-divider", { path, contentType: "image/png" });
});
