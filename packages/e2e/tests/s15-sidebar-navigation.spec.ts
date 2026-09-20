import { expect, test } from "@playwright/test";
import { openView, step } from "./helpers.js";

/**
 * S15 — Navigation: the Spec tree following the selected aspect (task 9.1).
 *
 * Given: the fixture's methodology has several aspects, including
 *   `modules` (`MOD-1`).
 * When: open the Diagram view and click the "modules" aspect's own tree
 *   header (the aspect chips are hidden while the sidebar is open — owner
 *   decision 2026-09-20 #1); type into the tree's filter box; toggle
 *   "Only this aspect".
 * Then: the Spec tree's "modules" group expands (header marked active)
 *   and the diagram breadcrumb reads "modules"; the filter narrows the
 *   tree down to the matching group; "Only this aspect" leaves exactly
 *   one group.
 *
 * The Agents/Ops-tab half of this scenario (select `coder-1` in the
 * Agents tab, select `SRC-BUG-1` in the Ops tab, load its own deep
 * link view) is plugin-only and covered by the plugin's own e2e
 * scenarios.
 */
test("S15 navigation: Spec tree follows the aspect", async ({ page }) => {
  await openView(page, "diagram");
  await step(page, null, "Diagram view opened, Spec tab active by default");

  // ── Tree header -> selects the aspect + diagram breadcrumb ────────────
  const modulesGroup = page.locator('[data-testid="tree-aspect-modules"]');
  await modulesGroup.waitFor({ state: "visible", timeout: 15_000 });
  await modulesGroup.click();
  await expect(modulesGroup).toHaveClass(/active/);
  // Only rendered while its group is expanded (`ElementTree.tsx`) — this is
  // the "tree follows the aspect" assertion, not just the header existing.
  await expect(page.locator('[data-element-id="MOD-1"]')).toBeVisible({ timeout: 10_000 });

  await page.locator(".diagram-viewport svg").waitFor({ state: "visible", timeout: 15_000 });
  await expect(page.locator(".diagram-breadcrumb--current")).toHaveText("modules");
  await step(page, null, "Modules tree header: group expanded + active, diagram breadcrumb reads modules");

  // ── Filter narrows the tree ────────────────────────────────────────────
  const groupsBefore = await page.locator(".aspect-group").count();
  expect(groupsBefore, "expected more than one aspect group before filtering").toBeGreaterThan(1);

  await page.locator(".tree-search input").fill("MOD-1");
  await expect(page.locator(".aspect-group")).toHaveCount(1);
  await expect(page.locator('[data-element-id="MOD-1"]')).toBeVisible();
  await step(page, null, "Filter 'MOD-1': tree shrinks to a single group");

  await page.locator(".tree-search input").fill("");
  await expect(page.locator(".aspect-group")).toHaveCount(groupsBefore);

  // ── "Only this aspect" leaves exactly one group ────────────────────────
  await page.locator('[data-testid="tree-only-aspect-toggle"]').click();
  await expect(page.locator(".aspect-group")).toHaveCount(1);
  await expect(page.locator('[data-testid="tree-aspect-modules"]')).toBeVisible();
  await step(page, null, "Only this aspect: exactly one group (modules)");
  await page.locator('[data-testid="tree-only-aspect-toggle"]').click();
});
