import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl } from "./helpers.js";

/**
 * S32 — the axis switcher (WID-012 / COM-510): one switcher carrying both
 * axes for elements of different types, the page address reproducing the
 * view, and a segmented control on tablet width.
 *
 * @implements WID-012
 * @implements COM-510
 */
test.use({ viewport: { width: 1440, height: 900 } });

const view = { time: "design", media: "text", window: "7d", viewTestId: "element-design-text" };

test("S32 one switcher with both axes for any element type @axes-switcher", async ({ page }) => {
  for (const elementId of ["MOD-1", "REQ-1"]) {
    await openElementViewByUrl(page, { elementId, ...view });
    const switcher = page.locator('[data-spec-id="WID-012"]');
    await expect(switcher).toHaveCount(1);
    await expect(switcher.locator('[data-testid="axis-switcher-time"]')).toBeVisible();
    await expect(switcher.locator('[data-testid="axis-switcher-media"]')).toBeVisible();
  }
});

test("S32 page address reproduces the view @axes-switcher", async ({ page }) => {
  await openElementViewByUrl(page, { elementId: "MOD-1", ...view });
  await page.reload({ waitUntil: "load" });
  const params = new URL(page.url()).searchParams;
  expect(params.get("element")).toBe("MOD-1");
  expect(params.get("time")).toBe("design");
  expect(params.get("media")).toBe("text");
  expect(params.get("window")).toBe("7d");
});

test("S32 tablet width collapses to the selected path and expands to tiles with usable hit targets @axes-switcher", async ({ page }) => {
  await page.setViewportSize({ width: 800, height: 900 });
  await openElementViewByUrl(page, { elementId: "MOD-1", ...view });
  await page.locator(".sidebar-drawer-toggle").click();
  const switcher = page.locator('[data-spec-id="WID-012"]');
  await expect(switcher.locator(".axis-switcher-path .axis-chip").first()).toBeVisible();
  await switcher.locator(".axis-switcher-path").click();
  await expect(switcher.locator('[data-testid="axis-switcher-time"]')).toBeVisible();
  await expect(switcher.locator('[data-testid="axis-switcher-media"]')).toBeVisible();
  for (const tab of await switcher.getByRole("tab").all()) {
    if (!(await tab.isVisible())) continue;
    const box = await tab.boundingBox();
    expect(box?.height ?? 0).toBeGreaterThanOrEqual(28);
    expect(box?.width ?? 0).toBeGreaterThanOrEqual(44);
  }
});

test("S32 design × dynamic opens the Interaction tab and keeps media=dynamic @axes-switcher @design-dynamic-axis", async ({ page }) => {
  await openElementViewByUrl(page, { elementId: "MOD-1", time: "design", media: "dynamic", window: "7d" });
  const view = page.locator('[data-testid="interaction-view"]');
  await expect(view).toBeVisible();
  await expect(page.getByRole("tab", { name: "Interaction" })).toHaveAttribute("aria-selected", "true");
  const params = new URL(page.url()).searchParams;
  expect(params.get("time")).toBe("design");
  expect(params.get("media")).toBe("dynamic");
  // Bordered tiles of the WID-012 matrix at 1440x900 (CON-071): a visible border on every tile.
  const tile = page.locator('[data-spec-id="WID-012"] [data-axis-cell]:visible').first();
  expect(await tile.evaluate((el) => getComputedStyle(el).borderTopWidth)).not.toBe("0px");
  await page.mouse.move(2, 2);
  await expect(view).toHaveScreenshot("axes-switcher-design-dynamic.png");
});

test("S32 switching each axis changes the address without reloading the shell @axes-switcher", async ({ page }) => {
  await openElementViewByUrl(page, { elementId: "MOD-1", ...view });
  await page.evaluate(() => {
    (window as unknown as { __shellMarker: string }).__shellMarker = "same-shell";
  });
  await page.locator('[data-testid="axis-time-run"]').click();
  await expect.poll(() => new URL(page.url()).searchParams.get("time")).toBe("run");
  await page.locator('[data-testid="axis-media-dynamic"]').click();
  await expect.poll(() => new URL(page.url()).searchParams.get("media")).toBe("dynamic");
  const params = new URL(page.url()).searchParams;
  expect(params.get("element")).toBe("MOD-1");
  expect(params.get("window")).toBe("7d");
  expect(await page.evaluate(() => (window as unknown as { __shellMarker?: string }).__shellMarker)).toBe("same-shell");
  await expect(page.locator('[data-testid="axis-time-run"]')).toHaveAttribute("aria-selected", "true");
  await expect(page.locator('[data-testid="axis-media-dynamic"]')).toHaveAttribute("aria-selected", "true");
});

test("S32 run axis offers Dynamic and the address reproduces run × dynamic @axes-switcher", async ({ page }) => {
  await openElementViewByUrl(page, { elementId: "MOD-1", time: "run", media: "dynamic", window: "7d" });
  await page.reload({ waitUntil: "load" });
  await expect(page.locator('[data-testid="axis-media-dynamic"]')).toHaveAttribute("aria-selected", "true");
  await expect(page.locator('[data-testid="view-event-graph"]')).toBeVisible();
  const params = new URL(page.url()).searchParams;
  expect(params.get("time")).toBe("run");
  expect(params.get("media")).toBe("dynamic");
});
