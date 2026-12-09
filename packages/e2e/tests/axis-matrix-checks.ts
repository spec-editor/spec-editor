import { expect, type Page } from "@playwright/test";
import { test } from "./console-guard.js";

/** Shared real-shell checks for S58 and S29. @implements CON-133 */
export async function checkAxisGeometry(page: Page, expanded: boolean): Promise<void> {
  await page.evaluate(() => document.fonts.ready);
  const root = page.getByTestId("axis-switcher");
  await expect(root).toBeVisible();
  const drawer = (await page.locator(".sidebar-drawer-toggle").isVisible())
    ? await page.locator(".sidebar-drawer-toggle").boundingBox() : null;
  const header = drawer ? await page.locator(".sidebar-drawer-header").boundingBox() : null;
  const panel = (await page.locator(".panel-left").boundingBox())!;
  const viewport = page.viewportSize()!;
  const targets = expanded
    ? root.locator('[data-axis-cell], [data-testid="axis-path"]:visible')
    : root.getByTestId("axis-path");
  const boxes = await targets.evaluateAll((els) => els.map((el) => {
    const r = el.getBoundingClientRect();
    const style = getComputedStyle(el);
    const focusOutset = style.outlineStyle === "none" ? 0
      : Math.max(0, parseFloat(style.outlineWidth) + parseFloat(style.outlineOffset));
    const hit = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
    const edgeHits = [[2, 2], [r.width - 2, 2], [2, r.height - 2], [r.width - 2, r.height - 2]]
      .every(([x, y]) => {
        const top = document.elementFromPoint(r.x + x, r.y + y);
        return top === el || (!!top && el.contains(top));
      });
    return { x: r.x, y: r.y, width: r.width, height: r.height,
      name: el.getAttribute("data-testid"),
      hit: hit === el || (!!hit && el.contains(hit)),
      hitTarget: hit?.closest("button")?.getAttribute("data-testid") ?? hit?.tagName,
      edgeHits,
      focusOutset,
      readable: el.scrollWidth <= el.clientWidth && el.scrollHeight <= el.clientHeight,
      minHeight: matchMedia("(pointer: coarse)").matches ? 44 : 32 };
  }));
  // Check the chips themselves as well as their enclosing pointer/focus target.
  const chips = await root.locator(".axis-chip:visible").evaluateAll(els => els.map(el => {
    const r = el.getBoundingClientRect();
    return { x: r.x, y: r.y, width: r.width, height: r.height,
      readable: el.scrollWidth <= el.clientWidth && el.scrollHeight <= el.clientHeight };
  }));
  // The outer first group includes Inbox above the named time tablist.
  const columns = expanded ? await root.locator(":scope > .axis-switcher-group").evaluateAll((els) =>
    els.map(el => {
      const b = el.getBoundingClientRect();
      return { x: b.x, y: b.y, width: b.width, height: b.height, right: b.right };
    })) : [];
  // Retain the measured state even when the first size, overlap or hit-test
  // assertion fails. A failed layout needs the same evidence as a passing one.
  await test.info().attach(`axis-geometry-${viewport.width}x${viewport.height}-${expanded ? "expanded" : "collapsed"}`, {
    body: JSON.stringify({ viewport, expanded, close: drawer, header, panel, columns, chips, targets: boxes }, null, 2),
    contentType: "application/json",
  });
  if (drawer) {
    expect(header, "the close control has its own header row").not.toBeNull();
    expect(drawer.y).toBeGreaterThanOrEqual(header!.y);
    expect(drawer.y + drawer.height).toBeLessThanOrEqual(header!.y + header!.height);
    expect(drawer.width).toBeGreaterThanOrEqual(44);
    expect(drawer.height).toBeGreaterThanOrEqual(44);
    expect(await page.locator(".sidebar-drawer-toggle").evaluate(el => {
      const r = el.getBoundingClientRect();
      return document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2)?.closest(".sidebar-drawer-toggle") === el;
    }), "the close control receives centre hit testing").toBe(true);
  }
  expect(boxes.length).toBeGreaterThan(0);
  for (const b of boxes) {
    expect(b.width).toBeGreaterThanOrEqual(44);
    expect(b.height).toBeGreaterThanOrEqual(b.minHeight);
    expect(b.readable, `${b.name}: the complete label fits the tile`).toBe(true);
    expect(b.hit, `${b.name} receives centre hit testing (actual: ${b.hitTarget})`).toBe(true);
    expect(b.edgeHits, `${b.name} receives hit testing at all four target corners`).toBe(true);
    expect(b.x).toBeGreaterThanOrEqual(panel.x);
    expect(b.x + b.width).toBeLessThanOrEqual(panel.x + panel.width);
    expect(b.y).toBeGreaterThanOrEqual(0);
    expect(b.y + b.height).toBeLessThanOrEqual(viewport.height);
    if (drawer) {
      expect(b.y - b.focusOutset, "every target and focus ring starts below the close control's header")
        .toBeGreaterThanOrEqual(header!.y + header!.height);
      expect(b.x - b.focusOutset < drawer.x + drawer.width && b.x + b.width + b.focusOutset > drawer.x
        && b.y - b.focusOutset < drawer.y + drawer.height && b.y + b.height + b.focusOutset > drawer.y,
      "the close control reserves space outside every pointer and focus target").toBe(false);
    }
  }
  for (const b of chips) {
    expect(b.readable, "each complete path label fits its chip").toBe(true);
    if (drawer) {
      expect(b.x < drawer.x + drawer.width && b.x + b.width > drawer.x
        && b.y < drawer.y + drawer.height && b.y + b.height > drawer.y,
      "the close control does not intersect a path chip").toBe(false);
    }
  }
  if (expanded) {
    expect(columns).toHaveLength(3);
    expect(Math.max(...columns.map(b => b.y)) - Math.min(...columns.map(b => b.y)),
      "time, media and view columns share one row within 2px").toBeLessThanOrEqual(2);
    expect(columns[0].right + 7).toBeLessThanOrEqual(columns[1].x);
    expect(columns[1].right + 7).toBeLessThanOrEqual(columns[2].x);
  } else {
    await expect(root.locator("[data-axis-cell]").first()).toBeHidden();
    expect(chips).toHaveLength(3);
    expect(Math.max(...chips.map(chip => chip.y)) - Math.min(...chips.map(chip => chip.y))).toBeLessThanOrEqual(1);
  }
}

/** @implements CON-133 — real pointer input, including clicks that select cells. */
export async function checkAxisPointer(page: Page): Promise<void> {
  const root = page.getByTestId("axis-switcher");
  const viewport = page.viewportSize()!;
  // Disabled slots remain pointer targets, but must not become clickable tabs.
  // Release outside the matrix to avoid committing a stroke while probing them.
  for (const cell of await root.locator("[data-axis-cell]").all()) {
    await cell.evaluate(el => {
      document.addEventListener("pointerdown", e => {
        if (e.composedPath().includes(el)) el.setAttribute("data-pointer-reached", "true");
      }, { capture: true, once: true });
    });
    const b = (await cell.boundingBox())!;
    await page.mouse.move(b.x + b.width / 2, b.y + b.height / 2);
    await page.mouse.down();
    await expect(cell).toHaveAttribute("data-pointer-reached", "true");
    await page.mouse.move(viewport.width - 2, viewport.height - 2);
    await page.mouse.up();
    await cell.evaluate(el => el.removeAttribute("data-pointer-reached"));
  }

  // Reset to Design/Text before each real click so a preceding selection does
  // not remove the next target from the catalog. Record the event at document
  // capture time because selecting a view can replace the clicked DOM node.
  const targets = await root.locator("[data-axis-cell]:not(:disabled)").evaluateAll(els =>
    els.map(el => el.getAttribute("data-testid")!));
  for (const id of targets) {
    await root.getByTestId("axis-time-design").click();
    await root.getByTestId("axis-media-text").click();
    const cell = root.getByTestId(id);
    await cell.evaluate(() => {
      delete document.documentElement.dataset.axisClicked;
      document.addEventListener("click", e => {
        const target = (e.target as Element).closest("[data-axis-cell]");
        document.documentElement.dataset.axisClicked = target?.getAttribute("data-testid") ?? "";
      }, { capture: true, once: true });
    });
    await cell.click();
    await expect(page.locator("html")).toHaveAttribute("data-axis-clicked", id);
    await expect(cell).toHaveAttribute("aria-selected", "true");
  }
  await page.locator("html").evaluate(el => el.removeAttribute("data-axis-clicked"));
  await root.getByTestId("axis-time-design").click();
  await root.getByTestId("axis-media-text").click();
}

/** @implements CON-130 @implements CON-114 @implements CON-133 */
export async function checkAxisKeyboard(page: Page): Promise<void> {
  const root = page.getByTestId("axis-switcher");
  for (const list of await root.getByRole("tablist").all()) {
    await expect(list).toHaveAccessibleName(/.+/);
    await expect(list.getByRole("tab")).not.toHaveCount(0);
  }
  await expect(root.getByRole("tablist")).toHaveCount(4);
  for (const name of ["Inbox", "Time axis", "Media axis", "View"]) {
    await expect(root.getByRole("tablist", { name, exact: true })).toBeVisible();
  }
  const design = root.getByTestId("axis-time-design");
  const run = root.getByTestId("axis-time-run");
  const text = root.getByTestId("axis-media-text");
  const inbox = root.getByTestId("axis-inbox-tile");
  const view = root.getByTestId("axis-switcher-view");
  await design.focus();
  await page.keyboard.press("ArrowDown");
  await expect(run).toBeFocused();
  expect(await run.evaluate(el => {
    const r = el.getBoundingClientRect();
    return document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2)?.closest("[data-axis-cell]") === el;
  }), "the roving keyboard target remains uncovered").toBe(true);
  const { width, height } = page.viewportSize()!;
  await captureAxisLayout(page, `matrix-${width}x${height}-keyboard-focus`);
  await expect(design).toHaveAttribute("aria-selected", "true");
  await expect(run).toHaveAttribute("tabindex", "-1");
  await page.keyboard.press("Tab");
  await expect(text).toBeFocused();
  await page.keyboard.press("Tab");
  await expect(view.locator('[aria-selected="true"]')).toBeFocused();
  await page.keyboard.press("Shift+Tab");
  await expect(text).toBeFocused();
  await page.keyboard.press("Shift+Tab");
  await expect(design).toBeFocused();
  await page.keyboard.press("ArrowUp");
  await expect(inbox).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(inbox).toHaveAttribute("aria-selected", "true");
  await expect(text).toHaveAttribute("aria-selected", "true");
  await expect(root.getByTestId("axis-switcher-time").locator('[aria-selected="true"]')).toHaveCount(0);
  await expect(view.locator("button:not(:disabled)")).toHaveCount(0);
  await checkAxisGeometry(page, true);
  await captureAxisLayout(page, `matrix-${width}x${height}-inbox-text`);
  await page.keyboard.press("Tab");
  await expect(text).toBeFocused();
  await page.keyboard.press("Shift+Tab");
  await expect(inbox).toBeFocused();
  await page.keyboard.press("ArrowDown");
  await expect(design).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(design).toHaveAttribute("aria-selected", "true");
  await expect(inbox).toHaveAttribute("aria-selected", "false");
  await expect(design).toHaveAttribute("tabindex", "0");
  await expect(text).toHaveAttribute("tabindex", "0");
  await expect(view.locator('[aria-selected="true"]')).toHaveAttribute("tabindex", "0");
  await view.locator('[aria-selected="true"]').focus();
  await page.keyboard.press("Tab");
  expect(await root.evaluate(el => el.contains(document.activeElement)), "Tab leaves the last column").toBe(false);
  await run.click();
  await text.click();
  await expect(root.getByTestId("axis-view-run-log")).toHaveAttribute("aria-selected", "true");
  await expect(run).toHaveAttribute("aria-selected", "true");
  await design.click();
  await text.click();
  await expect(design).toHaveAttribute("aria-selected", "true");
}

export async function captureAxisLayout(page: Page, name: string): Promise<void> {
  await page.evaluate(() => document.fonts.ready);
  const path = test.info().outputPath(`${name}.png`);
  await page.screenshot({ path, fullPage: true });
  await test.info().attach(name, { path, contentType: "image/png" });
}
