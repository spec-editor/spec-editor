import { expect, type Page } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl } from "./helpers.js";

/**
 * Docked Atlas inspector: no toolbar control is covered while it is open, the canvas
 * right edge equals innerWidth while it is closed, and Explore package shows only
 * for a package selection.
 *
 * @implements REQ-181
 */
const WIDTHS = [1440, 1100] as const;
const THEMES = ["light", "dark"] as const;

/** @implements REQ-181 — a narrow host keeps the inspector docked and remembers explicit toggles. */
for (const theme of THEMES) {
  test(`narrow inspector stays docked and remembers session state in ${theme} @atlas-inspector-narrow`, async ({ page }) => {
    await page.setViewportSize({ width: 640, height: 900 });
    await page.addInitScript((value) => localStorage.setItem("theme", value), theme);
    await openElementViewByUrl(page, { time: "design", media: "image", view: "atlas" });
    const canvas = page.getByTestId("canvas");
    const inspector = page.getByRole("complementary", { name: "Selection inspector" });
    await expect(canvas).toBeVisible();
    await expect(inspector).toHaveCount(0);

    const geometry = () => canvas.evaluate((element) => {
      const c = element.getBoundingClientRect();
      const root = element.closest(".se-atlas")!;
      const i = root.querySelector('aside[aria-label="Selection inspector"]');
      const layout = root.querySelector(".host-chrome")!;
      return {
        rootGap: Math.abs(root.getBoundingClientRect().right - innerWidth),
        dockGap: Math.abs(i ? c.right + parseFloat(getComputedStyle(layout).columnGap) - i.getBoundingClientRect().left : c.right - innerWidth),
        canvasWidth: c.width,
      };
    });
    await expect.poll(async () => (await geometry()).dockGap).toBeLessThanOrEqual(1);
    const closedWidth = (await geometry()).canvasWidth;
    await page.getByRole("button", { name: "Toggle inspector" }).click();
    await expect(inspector).toBeVisible();
    await expect(inspector).toHaveCSS("position", "relative");
    await expect.poll(async () => (await geometry()).dockGap).toBeLessThanOrEqual(1);
    expect((await geometry()).canvasWidth).toBeGreaterThan(0);
    expect((await geometry()).canvasWidth).toBeLessThan(closedWidth);
    expect((await geometry()).rootGap).toBeLessThanOrEqual(1);
    await expect(inspector.getByRole("button", { name: /Explore package/ })).toHaveCount(0);

    await page.reload();
    await expect(inspector).toBeVisible();
    await expect.poll(async () => (await geometry()).dockGap).toBeLessThanOrEqual(1);
    await inspector.getByRole("button", { name: "Close element details" }).click();
    await expect(inspector).toHaveCount(0);
    await expect.poll(async () => (await geometry()).canvasWidth).toBeCloseTo(closedWidth, 0);
    await page.reload();
    await expect(canvas).toBeVisible();
    await expect(inspector).toHaveCount(0);
    await expect.poll(async () => (await geometry()).dockGap).toBeLessThanOrEqual(1);
  });
}

async function shot(page: Page, name: string): Promise<void> {
  const path = test.info().outputPath(`${name}.png`);
  await page.screenshot({ path, fullPage: true });
  await test.info().attach(name, { path, contentType: "image/png" });
}

async function uncoveredControls(page: Page): Promise<string[]> {
  return page.evaluate(() => {
    const bad: string[] = [];
    const controls = document.querySelectorAll("#atlas-toolbar-host button, #atlas-toolbar-host input");
    controls.forEach((el) => {
      const r = el.getBoundingClientRect();
      if (!r.width || !r.height) return;
      const top = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
      if (!top || !(el === top || el.contains(top) || top.contains(el))) {
        bad.push((el.getAttribute("aria-label") || el.textContent || el.tagName).trim());
      }
    });
    return bad;
  });
}

for (const width of WIDTHS) {
  for (const theme of THEMES) {
    test(`docked inspector at ${width}px in ${theme} theme @atlas-inspector-dock`, async ({ page }) => {
      test.setTimeout(180_000);
      await page.setViewportSize({ width, height: 900 });
      await page.addInitScript((t) => window.localStorage.setItem("theme", t), theme);
      await openElementViewByUrl(page, { time: "design", media: "image", view: "atlas" });
      const canvas = page.getByTestId("canvas");
      await expect(canvas).toBeVisible({ timeout: 30_000 });
      await expect(page.locator("#atlas-toolbar-host")).toBeVisible();

      // An aspect is not a package: no Explore package. Drill into the implementation
      // aspect (its directories are packages), wait for the drill to settle, then select one.
      const inspector = page.getByRole("complementary", { name: "Selection inspector" });
      const aspect = canvas.locator('.react-flow__node:has([data-testid="aspect-implementation"])');
      await expect(aspect).toBeVisible({ timeout: 30_000 });
      await aspect.click();
      await expect(inspector).toBeVisible();
      await expect(inspector.getByRole("button", { name: /Explore package/ })).toHaveCount(0);
      await aspect.hover();
      await aspect.locator("button.uml-open").click();
      await expect(aspect.locator('[data-testid="aspect-implementation"]')).toHaveAttribute("data-expanded", "true", { timeout: 30_000 });
      await expect(canvas).toHaveAttribute("data-camera-state", "ready", { timeout: 30_000 });
      const pkg = canvas.locator('.react-flow__node:has([data-testid^="group-"]:not([data-testid^="group-@file:"]) button.uml-open)').first();
      await expect(pkg).toBeVisible({ timeout: 30_000 });
      await pkg.dispatchEvent("click");
      await expect(inspector.getByRole("button", { name: /Explore package/ })).toBeVisible();
      expect(await uncoveredControls(page)).toEqual([]);
      await shot(page, `inspector-open-${width}-${theme}`);

      // Close: the canvas takes the full width of the view.
      await inspector.getByRole("button", { name: "Close element details" }).click();
      await expect(inspector).toHaveCount(0);
      await expect
        .poll(async () => page.evaluate(() => {
          const c = document.querySelector('[data-testid="canvas"]')!.getBoundingClientRect();
          return Math.abs(c.right - window.innerWidth);
        }))
        .toBeLessThanOrEqual(1);
      await shot(page, `inspector-closed-${width}-${theme}`);
    });
  }
}

for (const width of WIDTHS) {
  for (const theme of THEMES) {
    test(`canvasRight equals innerWidth at ${width}px in ${theme} theme after drill and back @atlas-inspector-dock-matrix`, async ({ page }) => {
      test.setTimeout(180_000);
      await page.setViewportSize({ width, height: 900 });
      await page.addInitScript((t) => window.localStorage.setItem("theme", t), theme);
      await openElementViewByUrl(page, { time: "design", media: "image", view: "atlas" });
      const canvas = page.getByTestId("canvas");
      await expect(canvas).toBeVisible({ timeout: 30_000 });
      const inspector = page.getByRole("complementary", { name: "Selection inspector" });
      const canvasGap = (): Promise<number> =>
        page.evaluate(() => Math.abs(document.querySelector('[data-testid="canvas"]')!.getBoundingClientRect().right - window.innerWidth));
      const rootGap = (): Promise<number> =>
        page.evaluate(() => Math.abs(document.querySelector('[data-testid="canvas"]')!.closest(".se-atlas")!.getBoundingClientRect().right - window.innerWidth));

      // Below 1200 px the inspector starts collapsed; close it where it is open.
      await inspector.waitFor({ state: "visible", timeout: 5_000 }).catch(() => undefined);
      if (await inspector.count()) {
        await inspector.getByRole("button", { name: "Close element details" }).click();
        await expect(inspector).toHaveCount(0);
      }
      await expect.poll(canvasGap).toBeLessThanOrEqual(1);
      await shot(page, `matrix-closed-${width}-${theme}`);

      // Root edge survives drill and back.
      const pkg = canvas.locator(".react-flow__node:has(button.uml-open)").first();
      await expect(pkg).toBeVisible({ timeout: 30_000 });
      await pkg.hover();
      await pkg.locator("button.uml-open").click();
      await expect(canvas.locator(".react-flow__node").first()).toBeVisible({ timeout: 30_000 });
      await expect.poll(rootGap).toBeLessThanOrEqual(1);
      await page.getByRole("button", { name: "Back" }).click();
      await expect.poll(rootGap).toBeLessThanOrEqual(1);
      await expect.poll(canvasGap).toBeLessThanOrEqual(1);
      await shot(page, `matrix-after-back-${width}-${theme}`);
    });
  }
}
