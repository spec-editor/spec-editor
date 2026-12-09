import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl } from "./helpers.js";

/**
 * Atlas view on the deployed stand (frontend 3080): design × image renders at
 * least one node, never shows the plugin error state ("Unsupported host
 * snapshot version") and logs no console error; a stand screenshot is attached.
 *
 * @implements COM-1618
 * @implements REQ-174
 */
test("atlas view renders on the stand without the plugin error state @atlas-view-snapshot-version", async ({ page }) => {
  test.setTimeout(120_000);
  const consoleErrors: string[] = [];
  page.on("console", (msg) => {
    if (msg.type() === "error") consoleErrors.push(msg.text());
  });
  await page.setViewportSize({ width: 1440, height: 900 });
  await openElementViewByUrl(page, { time: "design", media: "image" });

  await page.getByRole("tablist", { name: "Media axis" }).getByRole("tab", { name: "Graph" }).click();
  await expect(page.getByTestId("canvas")).toBeVisible({ timeout: 30_000 });
  await expect(page.locator('[data-testid^="aspect-"], [data-testid^="element-"]').first()).toBeVisible({ timeout: 30_000 });

  await page.screenshot({ path: test.info().outputPath("atlas-view-render-stand.png"), fullPage: true });
  await test.info().attach("atlas-view-render-stand", { path: test.info().outputPath("atlas-view-render-stand.png"), contentType: "image/png" });

  await expect(page.getByText("Unsupported host snapshot version")).toHaveCount(0);
  await expect(page.locator('[data-state="error"]')).toHaveCount(0);
  expect(consoleErrors, "console errors on the Atlas view").toEqual([]);
});
