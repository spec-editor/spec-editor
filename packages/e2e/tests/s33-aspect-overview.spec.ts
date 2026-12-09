import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { openView, step } from "./helpers.js";

/**
 * S33 — aspect overview (WID-081): with nothing selected the design × image
 * view shows only top-level nodes (≤ ~60 plus a '+N more' node), and the
 * overview root carries `data-spec-id="WID-081"`.
 *
 * @implements WID-081
 */
const ROOT = '[data-spec-id="WID-081"]';

test("S33 aspect overview shows a bounded set of top-level nodes @aspect-overview", async ({ page }) => {
  // REQ-206: Atlas owns Traces; WID-081 is the separate Overview tab.
  await openView(page, "overview");
  const root = page.locator(ROOT);
  await expect(root).toBeVisible();
  const nodes = root.locator('[data-testid="aspect-overview-node"]');
  expect(await nodes.count(), "overview should render at least one node").toBeGreaterThan(0);
  expect(await nodes.count(), "overview is capped at about 60 nodes plus '+N more'").toBeLessThanOrEqual(61);
  await step(page, null, "aspect-overview", { description: "aspect overview, top-level nodes" });
});

const NODE = '[data-testid="aspect-overview-node"]';
const CRUMBS = '[data-testid="aspect-overview-breadcrumbs"]';

test.describe("aspect overview navigation at 1440x900", () => {
  test.use({ viewport: { width: 1440, height: 900 } });

  test.beforeEach(async ({ page }) => {
    await openView(page, "overview");
    await expect(page.locator(`${ROOT} ${NODE}`).first()).toBeVisible();
  });

  test("S33 top level has one node per aspect, larger blocks for more descendants @aspect-overview", async ({ page }) => {
    const sizes = await page.locator(`${ROOT} ${NODE}`).evaluateAll((els) =>
      els.map((el) => {
        const r = (el.querySelector("rect") as SVGRectElement).getBoundingClientRect();
        const m = (el.querySelector("text")?.textContent ?? "").match(/\((\d+)\)\s*$/);
        return { size: m ? Number(m[1]) : -1, area: r.width * r.height };
      }).filter((n) => n.size >= 0),
    );
    expect(sizes.length).toBeGreaterThan(1);
    const byArea = [...sizes].sort((a, b) => a.area - b.area);
    for (let i = 1; i < byArea.length; i++) {
      expect(byArea[i].size, "area order follows descendant count").toBeGreaterThanOrEqual(byArea[i - 1].size);
    }
  });

  test("S33 clicking a node expands one level in place and breadcrumbs lead back @aspect-overview", async ({ page }) => {
    const nodes = page.locator(`${ROOT} ${NODE}`);
    const crumbs = page.locator(`${ROOT} ${CRUMBS} button`);
    await expect(crumbs).toHaveCount(1);
    // An aspect node selects the aspect; its top-level elements replace the aspects.
    await nodes.first().click();
    await expect(nodes.first()).toBeVisible();
    const aspectLevel = await nodes.allTextContents();
    // An element node with descendants expands in place and adds a breadcrumb.
    const expandable = nodes.filter({ hasText: /\([1-9]\d*\)\s*$/ }).first();
    if (await expandable.count()) {
      await expandable.click();
      await expect(crumbs).toHaveCount(2);
      expect(await nodes.allTextContents()).not.toEqual(aspectLevel);
      await crumbs.first().click();
      await expect(crumbs).toHaveCount(1);
      expect(await nodes.allTextContents()).toEqual(aspectLevel);
    }
    await step(page, null, "aspect-overview-expanded", { description: "aspect overview after expanding a node" });
  });

  test("S33 node cap collapses the rest into one '+N more' node @aspect-overview", async ({ page }) => {
    const nodes = page.locator(`${ROOT} ${NODE}`);
    expect(await nodes.count()).toBeLessThanOrEqual(61);
    const more = nodes.filter({ hasText: /^\+\d+ more$/ });
    expect(await more.count()).toBeLessThanOrEqual(1);
    if (await more.count()) expect(await nodes.count()).toBe(61);
  });

  test("S33 top level places aspects left to right, Sources first and Implementation last @aspect-overview", async ({ page }) => {
    const placed = await page.locator(`${ROOT} ${NODE}[data-aspect]`).evaluateAll((els) =>
      els.map((el) => {
        const r = (el.querySelector("rect") as SVGRectElement).getBoundingClientRect();
        return { aspect: el.getAttribute("data-aspect") as string, x: r.left, y: r.top };
      }),
    );
    expect(placed.length).toBeGreaterThan(1);
    const byX = [...placed].sort((a, b) => a.x - b.x).map((n) => n.aspect);
    expect(byX[0], "Sources is leftmost").toBe("sources");
    expect(byX[byX.length - 1], "Implementation is rightmost").toBe("implementation");
    expect(byX, "DOM order equals left-to-right order").toEqual(placed.map((n) => n.aspect));
    await step(page, null, "aspect-overview-order", { description: "aspect overview, methodology order" });
  });
});
