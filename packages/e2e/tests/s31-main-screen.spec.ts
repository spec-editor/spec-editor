import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { OSS_ELEMENT_VIEW_AXES, openElementViewByUrl, step } from "./helpers.js";

/**
 * S31 — the main page is one screen: the element tree on the left, the
 * selected element's view on the right, no section menu and no section
 * pages. The address carries the element and the view, so opening it
 * reproduces the screen; the screenshot is the acceptance artifact.
 *
 * @implements SCR-006
 * @implements WID-012
 * @implements WID-014
 * @implements WID-108
 * @implements CON-075
 */
test("S31 main screen: tree left, element view right, no section menu @main-screen", async ({ page }) => {
  await openElementViewByUrl(page, { elementId: "MOD-1", time: "design", media: "text" });

  const screen = page.locator('[data-spec-id="SCR-006"]').first();
  await expect(screen).toBeVisible();
  const tree = screen.locator('[data-spec-id="WID-014"]').first();
  const view = screen.locator('[data-spec-id="WID-103"]').first();
  await expect(tree).toBeVisible();
  await expect(view).toBeVisible();

  const treeBox = await tree.boundingBox();
  const viewBox = await view.boundingBox();
  expect(treeBox && viewBox && treeBox.x + treeBox.width / 2 < viewBox.x + viewBox.width / 2,
    "tree sits to the left of the element view").toBe(true);

  // No section menu (Spec/Board/Timeline/Agents/Ops/Runs/Incident).
  await expect(page.locator('[data-testid="section-nav"], nav[aria-label*="ection" i]')).toHaveCount(0);

  // The address reproduces the screen.
  await page.reload({ waitUntil: "load" });
  const params = new URL(page.url()).searchParams;
  expect(params.get("element")).toBe("MOD-1");

  await step(page, null, "main-screen", { description: "SCR-006 main screen, MOD-1 design/text" });
});

const SIZES = [[1280, 720], [1920, 1080]] as const;
const THEMES = ["dark", "light"] as const;

// Six screens (design/run × text/image/dynamic), two sizes, two themes.
for (const [w, h] of SIZES) {
  for (const theme of THEMES) {
    for (const axes of OSS_ELEMENT_VIEW_AXES) {
      test(`S31 main screen shell ${axes.time}/${axes.media} ${w}x${h} ${theme} @main-screen`, async ({ page }) => {
        await page.setViewportSize({ width: w, height: h });
        await openElementViewByUrl(page, { elementId: "MOD-1", time: axes.time, media: axes.media });
        await page.evaluate((t) => {
          localStorage.setItem("theme", t);
          document.documentElement.setAttribute("data-theme", t);
        }, theme);

        // Ticker heads the left column, above the matrix and the tree; plain text, not a button.
        const ticker = page.locator('[data-spec-id="WID-108"]').first();
        const matrix = page.locator('[data-spec-id="WID-012"]').first();
        const tree = page.locator('[data-spec-id="WID-014"]').first();
        if (await ticker.count()) {
          const t = (await ticker.boundingBox())!;
          const m = (await matrix.boundingBox())!;
          const tr = (await tree.boundingBox())!;
          expect(t.y + t.height).toBeLessThanOrEqual(m.y + 1);
          expect(m.y + m.height).toBeLessThanOrEqual(tr.y + 1);
          expect(await ticker.evaluate((el) => el.closest("button, a") === null && el.querySelector("button, a") === null)).toBe(true);
        }

        // Main column starts at the top, first row within 8px, no horizontal scroll.
        const col = (await page.locator(".main-column").boundingBox())!;
        expect(col.y).toBe(0);
        const left = (await page.locator('[data-spec-id="WID-014"]').first().boundingBox())!;
        expect(left.x, "left column starts at the left edge").toBeLessThanOrEqual(1);
        const leftCol = await page.locator(".panel-left").boundingBox();
        if (leftCol) expect(leftCol.y).toBe(0);
        const first = (await page.locator(".main-column .slim-toolbar").boundingBox())!;
        expect(first.y).toBeLessThanOrEqual(8);
        expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);

        await step(page, null, `main-screen-${axes.time}-${axes.media}-${w}x${h}-${theme}`, {
          description: `SCR-006 ${axes.time}/${axes.media}, ${w}x${h}, ${theme}`,
        });
      });
    }
  }
}

// Before/after: the same screen opened fresh and again from its address must lay out identically.
for (const [w, h] of SIZES) {
  test(`S31 main screen before/after comparison ${w}x${h} @main-screen`, async ({ page }) => {
    await page.setViewportSize({ width: w, height: h });
    await openElementViewByUrl(page, { elementId: "MOD-1", time: "design", media: "text" });
    const measure = () =>
      page.evaluate(() => {
        const r = (sel: string) => document.querySelector(sel)?.getBoundingClientRect();
        const col = r(".main-column");
        const row = r(".main-column .slim-toolbar");
        return { colY: col?.y ?? null, colX: col?.x ?? null, rowY: row?.y ?? null };
      });
    const before = await measure();
    await step(page, null, `main-screen-before-${w}x${h}`, { description: `SCR-006 before, ${w}x${h}` });
    await page.reload({ waitUntil: "load" });
    await page.locator('[data-spec-id="SCR-006"]').first().waitFor();
    // CON-071: the left column is as wide as the matrix's widest label, which grows as plugin views register.
    await expect.poll(measure).toEqual(before);
    const after = await measure();
    await step(page, null, `main-screen-after-${w}x${h}`, { description: `SCR-006 after, ${w}x${h}` });
    expect(after).toEqual(before);
    await test.info().attach(`main-screen-comparison-${w}x${h}`, {
      body: JSON.stringify({ before, after }, null, 2),
      contentType: "application/json",
    });
  });
}

test("S31 no axis cell shows a bottom panel @main-screen", async ({ page }) => {
  await openElementViewByUrl(page, { elementId: "MOD-1", time: "design", media: "text" });
  const cellSel = '[data-spec-id="WID-012"] [data-axis-cell]:not(:disabled)';
  // Snapshot the ids first: the cell set changes as the path changes.
  const ids = await page.locator(cellSel).evaluateAll((els) => els.map((e) => e.getAttribute("data-testid") ?? ""));
  expect(ids.filter(Boolean).length).toBeGreaterThan(0);
  for (const id of ids.filter(Boolean)) {
    const cell = page.locator(`[data-spec-id="WID-012"] [data-testid="${id}"]`);
    if (!(await cell.count()) || !(await cell.isEnabled())) continue;
    await cell.click();
    await expect(page.locator('[data-testid*="bottom-panel"], [data-panel="bottom"], .bottom-panel')).toHaveCount(0);
  }
});
