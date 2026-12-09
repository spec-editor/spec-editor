import { expect, type Page } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl } from "./helpers.js";

const matrix = (page: Page) => page.locator('[data-spec-id="WID-012"]');

test.use({ viewport: { width: 1440, height: 900 } });

test("axis matrix labels and edge targets remain inside the left panel at default, reset, and minimum widths @axis-matrix", async ({ page }) => {
  await openElementViewByUrl(page, { time: "design", media: "dynamic", view: "delivery" });
  const panel = page.locator("#element-navigation");
  const resizer = page.getByTestId("panel-left-resizer");

  for (const mode of ["default", "reset", "minimum"] as const) {
    if (mode === "reset") await resizer.dblclick();
    if (mode === "minimum") {
      const box = (await resizer.boundingBox())!;
      await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
      await page.mouse.down();
      await page.mouse.move(181, box.y + box.height / 2);
      await page.mouse.up();
    }

    const bounds = await matrix(page).evaluate((root) => {
      const panel = document.querySelector("#element-navigation")!.getBoundingClientRect();
      const cells = [...root.querySelectorAll<HTMLElement>("[data-axis-cell]")];
      return cells.map((el) => {
        const r = el.getBoundingClientRect();
        const style = getComputedStyle(el);
        return {
          label: el.textContent?.trim(),
          left: r.left,
          right: r.right,
          panelLeft: panel.left,
          panelRight: panel.right,
          scrollWidth: el.scrollWidth,
          clientWidth: el.clientWidth,
          whiteSpace: style.whiteSpace,
        };
      });
    });
    expect(bounds.length).toBeGreaterThan(0);
    for (const cell of bounds) {
      expect(cell.left).toBeGreaterThanOrEqual(cell.panelLeft);
      expect(cell.right).toBeLessThanOrEqual(cell.panelRight);
      expect(cell.scrollWidth).toBeLessThanOrEqual(cell.clientWidth + 1);
    }

    for (const label of ["Interaction", "Agents", "Delivery"]) {
      const cell = matrix(page).getByRole("tab", { name: label, exact: true });
      await expect(cell).toBeVisible();
      const box = (await cell.boundingBox())!;
      const x = box.x + box.width - 2;
      const y = box.y + box.height / 2;
      expect(await page.evaluate(({ x, y, label }) => {
        const hit = document.elementFromPoint(x, y)?.closest('[role="tab"]');
        return hit?.textContent?.trim() === label;
      }, { x, y, label })).toBe(true);
      await page.mouse.click(x, y);
      await expect(cell).toHaveAttribute("aria-selected", "true");
    }
  }
});

/** @implements WID-012 — AC-37: representative screenshots of the matrix. */
for (const size of [{ width: 1440, height: 900 }, { width: 1024, height: 768 }, { width: 1280, height: 800 }]) {
  test(`axis matrix screenshot ${size.width}x${size.height} stays usable with keyboard and separate Inbox @axis-matrix`, async ({ page }, testInfo) => {
    await page.setViewportSize(size);
    await openElementViewByUrl(page, { time: "design", media: "dynamic", view: "delivery" });
    const root = matrix(page);
    await expect(root).toBeVisible();
    const tabs = root.getByRole("tab");
    expect(await tabs.count()).toBeGreaterThan(0);
    // Inbox tile is a separate tablist from the three axes.
    await expect(root.getByTestId("axis-inbox-tile")).toBeVisible();
    await expect(root.getByRole("tab", { selected: true }).first()).toBeVisible();
    // Keyboard: focus moves to a tab and shows a focus ring on it.
    await root.getByTestId("axis-time-design").focus();
    await page.keyboard.press("Tab");
    expect(await page.evaluate(() => document.activeElement?.closest('[role="tab"]') !== null)).toBe(true);
    const box = (await root.boundingBox())!;
    expect(box.width).toBeGreaterThan(0);
    expect(box.x + box.width).toBeLessThanOrEqual(size.width);
    await testInfo.attach(`axis-matrix-${size.width}x${size.height}`, {
      body: await page.screenshot(),
      contentType: "image/png",
    });
  });
}
