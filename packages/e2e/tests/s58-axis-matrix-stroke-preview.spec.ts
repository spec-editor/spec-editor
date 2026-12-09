import { expect, type Page } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl } from "./helpers.js";

/**
 * S58 — AxisMatrix live stroke preview: the held stroke from Design to Run and
 * its release (CON-079).
 *
 * @implements CON-079
 */
type Pt = { x: number; y: number };
type Rect = { x: number; y: number; width: number; height: number };

const matrix = (page: Page) => page.locator('[data-spec-id="WID-012"]');
const tile = (page: Page, testId: string) => matrix(page).getByTestId(testId);
const tileBox = async (page: Page, testId: string): Promise<Rect> => (await tile(page, testId).boundingBox())!;
const mid = (b: Rect): Pt => ({ x: b.x + b.width / 2, y: b.y + b.height / 2 });
const viewIds = (page: Page) =>
  matrix(page)
    .locator('[data-axis-column="3"]')
    .evaluateAll((els) => els.map((el) => el.getAttribute("data-testid")!));

/** Viewport-space start of every press-time arrow in WID-012. */
const pressArrowStarts = (page: Page) =>
  matrix(page)
    .locator('[data-testid="axis-press-arrows"] path[marker-end]')
    .evaluateAll((els) =>
      (els as SVGPathElement[]).map((el) => {
        const p = el.getPointAtLength(0).matrixTransform(el.getScreenCTM()!);
        return { x: p.x, y: p.y };
      }),
    );
const within = (p: Pt, b: Rect, by: number) =>
  p.x >= b.x - by && p.x <= b.x + b.width + by && p.y >= b.y - by && p.y <= b.y + b.height + by;
// on the tile's border (±2 px): inside the box grown by 2, outside the box shrunk by 2
const onBorder = (p: Pt, b: Rect) => within(p, b, 2) && !within(p, b, -2);

test("axis-matrix preview-hold-release", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", (err) => errors.push(err.message));
  page.on("console", (msg) => {
    if (msg.type() === "error") errors.push(msg.text());
  });
  const toasts = page.locator('[role="alert"]:not(#__next-route-announcer__), .toast-error, [data-testid="error-toast"]');
  const shot = async (name: string) => {
    const p = test.info().outputPath(`${name}.png`);
    await page.screenshot({ path: p });
    await test.info().attach(name, { path: p, contentType: "image/png" });
  };

  await page.setViewportSize({ width: 1440, height: 900 });
  await openElementViewByUrl(page, { time: "design", media: "text" });
  const column3 = matrix(page).locator('[data-axis-column="3"]');
  await expect(tile(page, "axis-time-design")).toHaveAttribute("aria-selected", "true");
  await expect(column3.and(page.locator('[aria-selected="true"]'))).toHaveCount(1);
  const address = page.url();

  const design = await tileBox(page, "axis-time-design");
  const run = await tileBox(page, "axis-time-run");
  await page.mouse.move(mid(design).x, mid(design).y);
  await page.mouse.down();
  await page.mouse.move(mid(run).x, mid(run).y, { steps: 8 });

  await expect(tile(page, "axis-time-run")).toHaveClass(/\bpressed\b/);
  await expect(matrix(page).locator(".section-tab.pressed")).toHaveCount(1);
  await expect(tile(page, "axis-view-run-log")).toHaveClass(/\bhint\b/);
  // every listed view has the hint style, none the active one
  for (const view of await column3.all()) {
    await expect(view).toHaveClass(/\bhint\b/);
    await expect(view).not.toHaveClass(/\bactive\b/);
  }
  const previewed = await viewIds(page);
  await expect
    .poll(async () => {
      const starts = await pressArrowStarts(page);
      return starts.length > 0 && starts.every((p) => onBorder(p, run));
    })
    .toBe(true);
  expect(page.url()).toBe(address);
  await shot("stroke-preview-mid-stroke");

  await page.mouse.up();
  await expect(page).toHaveURL(/[?&]time=run(&|$)/);
  await expect(tile(page, "axis-time-run")).toHaveAttribute("aria-selected", "true");
  await expect(tile(page, "axis-media-text")).toHaveAttribute("aria-selected", "true");
  await expect(tile(page, "axis-view-run-log")).toHaveAttribute("aria-selected", "true");
  await expect(page.getByTestId("run-text-log")).toBeVisible();
  // the committed Run × Text pair lists the same views the preview showed
  expect(await viewIds(page)).toEqual(previewed);
  await shot("stroke-preview-released");
  await expect(toasts).toHaveCount(0);
  expect(errors, "no console error").toEqual([]);
});
