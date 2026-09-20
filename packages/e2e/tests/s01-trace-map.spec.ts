import { expect, test } from "@playwright/test";
import { openView, step } from "./helpers.js";

/**
 * S1 — Trace map: open, filter, click a violated node, inspector shows why.
 *
 * Given: SRC-BUG-1 (open bug) --violates--> MOD-1 (module, requirement leaf);
 *   IMP-1 --implements--> MOD-1.
 * When: open the trace map, toggle "Only unhealthy", then click MOD-1;
 * Then: the graph renders nodes, the unhealthy filter shrinks the node
 *   count without emptying it, MOD-1's inspector panel shows health
 *   "Violated" with a reason naming SRC-BUG-1.
 *   the changes ring (Contract 6.2b).
 *
 * See SCENARIOS.md for the full given/when/then writeup.
 */
test("S1 trace map: filter + violated-node inspector", async ({ page }) => {
  await openView(page, "trace");
  await step(page, null, "Trace map opened");

  const nodes = page.locator('[data-testid="view-trace"] .react-flow__node');
  const initialCount = await nodes.count();
  expect(initialCount, "trace map should render at least one node").toBeGreaterThan(0);

  const onlyUnhealthy = page.getByRole("button", { name: "Only unhealthy" });
  await onlyUnhealthy.click();
  await page.waitForTimeout(300);
  await step(page, null, "Only unhealthy filter applied");

  const filteredCount = await nodes.count();
  expect(filteredCount, "unhealthy filter should still show something").toBeGreaterThan(0);
  expect(filteredCount, "unhealthy filter should narrow the graph").toBeLessThan(initialCount);

  const mod1 = nodes.filter({ has: page.locator(".graph-node-card__id", { hasText: "MOD-1" }) });
  await expect(mod1).toHaveCount(1);
  await mod1.click();
  await step(page, null, "MOD-1 selected");

  const badge = page.locator('[data-testid="view-trace"] .graph-inspector-health-badge');
  await expect(badge).toHaveText("Violated");
  const reason = page.locator('[data-testid="view-trace"] .graph-inspector-reason');
  await expect(reason).toContainText("SRC-BUG-1");

  // The Changes overlay (run edits highlighted on the map) belongs to the
  // Pro plugin; the OSS scenario ends at the spec-level traceability check.
});
