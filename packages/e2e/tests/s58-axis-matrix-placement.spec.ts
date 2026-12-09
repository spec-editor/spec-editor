import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { openView, step } from "./helpers.js";
import { checkAxisGeometry } from "./axis-matrix-checks.js";

/**
 * S58 — axis-matrix placement: at every supported window size all cells of
 * the matrix lie inside the viewport and nothing (the header bar) covers them.
 *
 * @implements CON-075
 * @implements CON-133
 */
const SIZES = [
  { width: 1440, height: 900 },
  { width: 1280, height: 720 },
  { width: 1024, height: 700 },
];

test.describe("s58-axis-matrix placement", () => {
  for (const { width, height } of SIZES) {
    test(`${width}x${height}: all cells inside viewport, not intercepted`, async ({ page }) => {
      await page.setViewportSize({ width, height });
      await openView(page, "trace");
      const cells = page.locator('[data-spec-id="WID-012"] [data-axis-cell]');
      // Inbox and catalog views change the cell count. Check every rendered
      // tile, including disabled view slots, rather than the former eight.
      await expect(cells.first()).toBeVisible();
      await expect(page.getByTestId("axis-inbox-tile")).toBeVisible();
      await checkAxisGeometry(page, true);

      for (const [i, cell] of (await cells.all()).entries()) {
        await expect(cell).toBeVisible();
        const box = await cell.boundingBox();
        expect(box, `cell ${i} has a box`).not.toBeNull();
        const b = box!;
        expect(b.x, `cell ${i} x`).toBeGreaterThanOrEqual(8);
        expect(b.y, `cell ${i} y`).toBeGreaterThanOrEqual(8);
        expect(b.x + b.width, `cell ${i} right edge`).toBeLessThanOrEqual(width);
        expect(b.y + b.height, `cell ${i} bottom edge`).toBeLessThanOrEqual(height);

        const cx = b.x + b.width / 2;
        const cy = b.y + b.height / 2;
        const hit = await cell.evaluate((el, [x, y]) => {
          const top = document.elementFromPoint(x, y);
          return !!top && (top === el || el.contains(top));
        }, [cx, cy]);
        expect(hit, `elementFromPoint at centre of cell ${i}`).toBe(true);
      }

      await step(page, null, `axis matrix corner ${width}x${height}`);
      await page.screenshot({
        path: test.info().outputPath(`corner-${width}x${height}.png`),
        clip: { x: 0, y: 0, width: Math.min(width, 480), height: 160 },
      });
    });
  }
});

for (const { width, height } of [
  { width: 1280, height: 720 },
  { width: 1920, height: 1080 },
]) {
  test(`s58-axis-matrix two-column shell ${width}x${height}`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    await openView(page, "trace");
    await expect(page.locator(".appbar-shell")).toHaveCount(0);
    await expect(page.locator(".viewbar")).toHaveCount(0);
    const left = (await page.locator(".panel-left").first().boundingBox())!;
    const matrix = (await page.locator('[data-spec-id="WID-012"]').first().boundingBox())!;
    const tree = (await page.locator('[data-spec-id="WID-014"]').first().boundingBox())!;
    const main = (await page.locator(".main-column").first().boundingBox())!;
    const firstRow = (await page.locator(".main-column > .slim-toolbar").boundingBox())!;
    console.log(JSON.stringify({ width, height, leftTop: left.y, matrixY: matrix.y, treeY: tree.y, mainTop: main.y, firstRowTop: firstRow.y }));
    expect(left.y, "left column starts at y=0").toBe(0);
    expect(firstRow.y, "main first row near top").toBeLessThanOrEqual(8);
    expect(matrix.y + matrix.height, "matrix above tree").toBeLessThanOrEqual(tree.y + 1);
    await step(page, null, `axis matrix two-column ${width}x${height}`);
    await page.screenshot({ path: test.info().outputPath(`two-column-${width}x${height}.png`) });
  });
}
