import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { openView } from "./helpers.js";

/**
 * CON-160 / CON-161 — one selector for element state, labelled counts.
 * The tree dot, the element card chip and the Delivery badge carry the label
 * produced by selectElementState; no screen pairs confirmed with verifying.
 *
 * @implements CON-160
 * @implements CON-161
 */
const ELEMENT = "MOD-1";
const CONFLICT = /confirmed.*verify running|verify running.*confirmed|release done.*verify (running|failed|none)/;

test("CON-160 card, tree and Delivery show one state @element-state-single", async ({ page }) => {
  await openView(page, "diagram");
  const dot = page.locator('[data-testid^="tree-state-"]').first();
  await expect(dot).toBeAttached();
  const id = (await dot.getAttribute("data-testid"))!.replace("tree-state-", "");
  const treeLabel = await dot.getAttribute("data-state-label");
  expect(treeLabel).toBeTruthy();

  await openView(page, "diagram", { element: id });
  const chip = page.locator('[data-testid="design-header-status"]').first();
  await expect(chip).toBeVisible();
  expect(await chip.getAttribute("data-state-label")).toBe(treeLabel);

  await openView(page, "board");
  for (const label of await page.locator('[data-testid="delivery-status-badge"]').evaluateAll((els) => els.map((e) => e.getAttribute("data-state-label") ?? ""))) {
    expect(label).not.toMatch(CONFLICT);
  }
  expect(treeLabel).not.toMatch(CONFLICT);
  await page.screenshot({ path: test.info().outputPath("element-state-single.png") });
});

test("CON-161 every count says what it counts @counts-labelled", async ({ page }) => {
  await openView(page, "diagram");
  const tree = page.locator('[data-spec-id="WID-014"]');
  await tree.locator(".tree-search input").fill(ELEMENT);
  const count = tree.locator('[data-testid="spec-count"]');
  await expect(count).toHaveText(/^\d+ shown of \d+ total$/);
  expect(await count.getAttribute("data-count-label")).toMatch(/^\d+ shown of \d+ total$/);

  await openView(page, "overview");
  const root = page.locator('[data-spec-id="WID-081"]');
  await expect(root.locator('[data-testid="aspect-overview-node"]').first()).toBeVisible();
  const nodes = root.locator('[data-testid="aspect-overview-node"] > title');
  expect(await nodes.count()).toBeGreaterThan(0);
  for (const t of await nodes.allTextContents()) {
    if (/\d/.test(t)) expect(t).toMatch(/\d+ \w+ of \d+ \w+/);
  }
});
