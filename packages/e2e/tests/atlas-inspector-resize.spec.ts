import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl } from "./helpers.js";

/**
 * The Atlas right column is resized by the shared side panel resizer and keeps its width
 * across reload.
 *
 * @implements REQ-211
 * @implements CON-107
 */
test("Model inspector resizes within limits and keeps width @atlas-inspector-resize", async ({ page }) => {
  test.setTimeout(180_000);
  await page.setViewportSize({ width: 1441, height: 900 });
  await openElementViewByUrl(page, { time: "design", media: "image", view: "atlas" });
  await expect(page.getByTestId("canvas")).toBeVisible({ timeout: 30_000 });
  const inspector = page.getByRole("complementary", { name: "Selection inspector" });
  const handle = page.getByTestId("atlas-inspector-resizer");
  await expect(inspector).toBeVisible();
  await expect(handle).toBeVisible();
  const width = async () => Math.round((await inspector.boundingBox())!.width);
  const before = await width();

  const box = (await handle.boundingBox())!;
  const y = box.y + box.height / 2;
  await page.mouse.move(box.x + box.width / 2, y);
  await page.mouse.down();
  await page.mouse.move(box.x + box.width / 2 - 100, y, { steps: 5 });
  await page.mouse.up();
  const wider = await width();
  expect(Math.abs(wider - (before + 100))).toBeLessThanOrEqual(2);

  await handle.focus();
  await page.keyboard.press("ArrowLeft");
  expect(await width()).toBeGreaterThan(wider);

  // Limits: far drag right clamps to the minimum of the detail panels.
  const b2 = (await handle.boundingBox())!;
  await page.mouse.move(b2.x + 5, y);
  await page.mouse.down();
  await page.mouse.move(b2.x + 1000, y, { steps: 5 });
  await page.mouse.up();
  expect(await width()).toBe(280);
  await handle.dblclick();
  const kept = await width();

  await handle.focus();
  await page.keyboard.press("ArrowLeft");
  const chosen = await width();
  expect(chosen).toBeGreaterThan(kept);
  await page.reload();
  await expect(inspector).toBeVisible({ timeout: 30_000 });
  expect(await width()).toBe(chosen);

  // Close and reopen the inspector: the width is kept.
  await inspector.getByRole("button", { name: "Close element details" }).click();
  await expect(inspector).toBeHidden();
  await page.getByTestId("canvas").locator(".react-flow__node").first().click();
  await expect(inspector).toBeVisible();
  expect(await width()).toBe(chosen);

  // A fractional 60% cap must clamp down for keyboard and restored widths.
  await handle.press("End");
  await handle.press("ArrowLeft");
  expect(await width()).toBe(864);
  await expect(handle).toHaveAttribute("aria-valuenow", "864");
  await page.evaluate(() => localStorage.setItem("specEditor.panelRightWidth", "9999"));
  await page.reload();
  await expect(inspector).toBeVisible({ timeout: 30_000 });
  expect(await width()).toBe(864);

  const path = test.info().outputPath("atlas-inspector-resize.png");
  await page.screenshot({ path, fullPage: true });
  await test.info().attach("atlas-inspector-resize", { path, contentType: "image/png" });
});
