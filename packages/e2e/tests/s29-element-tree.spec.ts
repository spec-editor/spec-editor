import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { openView, step } from "./helpers.js";
import { captureAxisLayout, checkAxisGeometry, checkAxisKeyboard } from "./axis-matrix-checks.js";

/**
 * S29 — the permanent element tree (WID-014, COM-509): always visible on the
 * left, filters, sets the right-side context, counters arrive in one read.
 *
 * @implements WID-014
 * @implements COM-509
 */
test("S29 element tree @element-tree: visible, filters, one list call", async ({ page }) => {
  const listCalls: string[] = [];
  page.on("request", (req) => {
    const body = req.postData() ?? "";
    if (req.method() === "POST" && body.includes("list_all_elements")) listCalls.push(body);
  });

  // REQ-038 is "at most one list call per page load": only the last
  // load's calls are counted.
  page.on("framenavigated", (f) => {
    if (f === page.mainFrame()) listCalls.length = 0;
  });

  await openView(page, "diagram");
  const tree = page.locator('[data-spec-id="WID-014"]');
  await expect(tree).toBeVisible();
  await expect(tree.locator(".aspect-count").first()).toBeVisible();
  expect(listCalls.length, "tree counters come from a single list call per page load").toBeLessThanOrEqual(1);
  await step(page, null, "Element tree visible with counters");

  await tree.locator('[data-testid="tree-aspect-implementation"]').click();
  const group = tree.locator(".aspect-group", { has: page.locator('[data-testid="tree-aspect-implementation"]') });
  const firstRow = group.locator("[data-element-id]").first();
  await expect(firstRow).toBeVisible();
  const knownId = (await firstRow.getAttribute("data-element-id")) ?? "";
  await firstRow.click();
  await expect(tree).toBeVisible();
  await step(page, null, "Node selected, tree still visible");

  await tree.locator(".tree-search input").fill(knownId);
  await expect(tree.locator(`[data-element-id="${knownId}"]`)).toBeVisible();
  await tree.locator('[data-testid="tree-reset-filters"]').click();

  await page.setViewportSize({ width: 820, height: 900 });
  await step(page, null, "Tablet width");
});

/** @implements WID-014 @implements SCR-006 @implements CON-133 — drawer interaction and hit testing. */
for (const [width, height, orientation] of [[860, 700, "wide"], [768, 1024, "portrait"], [1024, 768, "landscape"], [1440, 900, "desktop"]] as const) {
  test(`S29 tablet ${orientation} navigation drawer @element-tree`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    await openView(page, "diagram");
    const tree = page.locator('[data-spec-id="WID-014"]');
    const toolbar = page.locator(".slim-toolbar").first();
    if (width <= 900) {
      const open = page.getByRole("button", { name: "Open navigation" });
      await expect(open).toBeVisible();
      await expect(tree).toBeHidden();
      const backdrop = page.locator(".sidebar-drawer-backdrop");
      await expect(backdrop).toHaveCount(0);
      await captureAxisLayout(page, `tablet-${orientation}-drawer-closed`);

      await open.click();
      const close = page.locator(".sidebar-drawer-toggle");
      await expect(close).toHaveAccessibleName("Close navigation");
      await expect(close).toBeVisible();
      await expect(close).toBeFocused();
      await expect(tree).toBeVisible();
      await expect(backdrop).toBeVisible();
      const backdropBox = await backdrop.boundingBox();
      expect(backdropBox).not.toBeNull();
      expect(backdropBox!.x).toBeGreaterThanOrEqual(250);
      expect(backdropBox!.width).toBeGreaterThan(0);
      expect(backdropBox!.height).toBeGreaterThan(0);
      const pointerIntercepted = await page.evaluate(({ x, y }) =>
        Boolean(document.elementFromPoint(x, y)?.closest(".sidebar-drawer-backdrop")),
        { x: backdropBox!.x + backdropBox!.width / 2, y: backdropBox!.y + backdropBox!.height / 2 });
      expect(pointerIntercepted, "backdrop intercepts pointers outside the drawer").toBe(true);
      await checkAxisGeometry(page, false);
      await captureAxisLayout(page, `tablet-${orientation}-matrix-collapsed`);
      const path = page.getByTestId("axis-path");
      await path.focus();
      await page.keyboard.press("Enter");
      await expect(path).toHaveAttribute("aria-expanded", "true");
      await checkAxisGeometry(page, true);
      await checkAxisKeyboard(page);
      await captureAxisLayout(page, `tablet-${orientation}-matrix-expanded`);

      await page.keyboard.press("Escape");
      await expect(open).toBeFocused();
      await expect(tree).toBeHidden();
      const toolbarBox = await toolbar.boundingBox();
      expect(toolbarBox).not.toBeNull();
      const toolbarHit = await page.evaluate(({ x, y }) =>
        Boolean(document.elementFromPoint(x, y)?.closest(".slim-toolbar")),
        { x: Math.min(width - 2, Math.max(1, toolbarBox!.x + toolbarBox!.width / 2)), y: toolbarBox!.y + toolbarBox!.height / 2 });
      expect(toolbarHit, "main toolbar receives pointer hit testing while drawer is closed").toBe(true);
      await captureAxisLayout(page, `tablet-${orientation}-drawer-closed`);

      await open.click();
      await expect(tree).toBeVisible();
      const closeBackdropBox = await backdrop.boundingBox();
      expect(closeBackdropBox).not.toBeNull();
      await backdrop.click({ position: { x: closeBackdropBox!.width / 2, y: closeBackdropBox!.height / 2 } });
      await expect(tree).toBeHidden();
      await expect(open).toBeFocused();
      // The close button itself must remain reachable in both matrix states.
      await open.click();
      await path.click();
      await checkAxisGeometry(page, false);
      await close.click();
      await expect(tree).toBeHidden();
      await expect(open).toBeFocused();
      await open.click();
      await path.click();
      await checkAxisGeometry(page, true);
      await close.focus();
      await page.keyboard.press("Enter");
      await expect(tree).toBeHidden();
      await expect(open).toBeFocused();
    } else {
      await expect(page.getByRole("button", { name: /navigation/ })).toBeHidden();
      await expect(tree).toBeVisible();
      await expect(page.locator(".sidebar-drawer-backdrop")).toHaveCount(0);
      const treeBox = await tree.boundingBox();
      const mainBox = await page.locator(".main-column").boundingBox();
      expect(treeBox).not.toBeNull();
      expect(mainBox).not.toBeNull();
      expect(treeBox!.x + treeBox!.width).toBeLessThanOrEqual(mainBox!.x + 1);
      await expect(toolbar).toBeVisible();
      await checkAxisGeometry(page, true);
      await checkAxisKeyboard(page);
      await captureAxisLayout(page, `tablet-${orientation}-permanent`);
    }
  });
}

test("S29 tablet rotation keeps the loaded tree reachable @element-tree", async ({ page }) => {
  await page.setViewportSize({ width: 768, height: 1024 });
  await openView(page, "diagram");
  const tree = page.locator('[data-spec-id="WID-014"]');
  const toggle = page.locator(".sidebar-drawer-toggle");
  const backdrop = page.locator(".sidebar-drawer-backdrop");

  await expect(tree).toBeHidden();
  await expect(backdrop).toHaveCount(0);
  await toggle.click();
  await expect(tree).toBeVisible();
  await expect(tree.locator(".aspect-count").first()).toBeVisible();
  await expect(backdrop).toBeVisible();
  await checkAxisGeometry(page, false);
  await captureAxisLayout(page, "tablet-rotation-portrait-collapsed");
  const path = page.getByTestId("axis-path");
  await path.click();
  await checkAxisGeometry(page, true);
  await checkAxisKeyboard(page);
  await captureAxisLayout(page, "tablet-rotation-portrait-expanded");

  await page.setViewportSize({ width: 1024, height: 768 });
  await expect(toggle).toBeHidden();
  await expect(backdrop).toHaveCount(0);
  await expect(tree).toBeVisible();
  const treeBox = await tree.boundingBox();
  const mainBox = await page.locator(".main-column").boundingBox();
  expect(treeBox).not.toBeNull();
  expect(mainBox).not.toBeNull();
  expect(treeBox!.x + treeBox!.width).toBeLessThanOrEqual(mainBox!.x + 1);
  await checkAxisGeometry(page, true);
  await checkAxisKeyboard(page);
  await captureAxisLayout(page, "tablet-rotation-landscape-permanent");

  await page.setViewportSize({ width: 768, height: 1024 });
  await expect(toggle).toBeVisible();
  await expect(tree).toBeVisible();
  await expect(backdrop).toBeVisible();
  await expect(path).toHaveAttribute("aria-expanded", "true");
  await checkAxisGeometry(page, true);
  await path.click();
  await checkAxisGeometry(page, false);
  await captureAxisLayout(page, "tablet-rotation-portrait-returned");
});
