import { expect, type Page } from "@playwright/test";
import { test } from "./console-guard.js";
import { mcpCallTool, openElementViewByUrl, readPorts, step, uiLabel } from "./helpers.js";

/** An in-delivery bug: no accepted analysis yet, nothing derived from it. */
const OPEN_BUG = "SRC-BUG-923";

/** A refused write or link answers `status: error` without `isError`. */
async function seed(mcpPort: number, tool: string, args: Record<string, unknown>): Promise<void> {
  const text = await mcpCallTool(mcpPort, tool, args);
  if (/"status":\s*"error"/.test(text)) throw new Error(`seed ${tool} ${JSON.stringify(args)} refused: ${text}`);
}

/**
 * S1 — Run × image trace map: open, filter, click a violated node, inspector shows why.
 *
 * Given: the seeded in-delivery bug OPEN_BUG --violates--> MOD-1 (module);
 *   IMP-1 --implements--> MOD-1. The fixture's SRC-BUG-1 also violates MOD-1,
 *   but it is released (IMP-1, derived from it, is confirmed), so CON-118
 *   does not count it as an open defect.
 * When: open the trace map with MOD-1 selected (no selection shows the
 *   aspect overview, WID-081), toggle "Only unhealthy", then click MOD-1;
 * Then: the graph renders nodes, the unhealthy filter shrinks the node
 *   count without emptying it, MOD-1's inspector panel shows health
 *   "Violated" with a reason naming the open bug.
 *
 * See SCENARIOS.md for the full given/when/then writeup.
 */
test("S1 Run trace map: filter + violated-node inspector @mcp-write-delete", async ({ page }) => {
  const { mcpPort } = readPorts();
  await seed(mcpPort, "write_element", {
    intent: "create",
    id: OPEN_BUG,
    aspect: "sources",
    element_type: "source",
    title: "Trace map in-delivery bug",
    derived_from: [],
  });
  try {
    await seed(mcpPort, "add_relationship", { source_id: OPEN_BUG, rel_type: "violates", target_id: "MOD-1" });
    await runScenario(page);
  } finally {
    await mcpCallTool(mcpPort, "delete_element", { element_id: OPEN_BUG, force: true });
  }
});

async function runScenario(page: Page): Promise<void> {
  await openElementViewByUrl(page, { elementId: "MOD-1", time: "run", media: "image", view: "lifecycle" });
  await step(page, null, "Trace map opened");

  const nodes = page.locator('[data-testid="view-run-image"] .react-flow__node');
  await expect(nodes.first()).toBeVisible();
  const initialCount = await nodes.count();
  expect(initialCount, "trace map should render at least one node").toBeGreaterThan(0);

  const onlyUnhealthy = page.getByRole("button", { name: uiLabel("graphOnlyUnhealthy") });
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

  const badge = page.locator('[data-testid="view-run-image"] .graph-inspector-health-badge');
  await expect(badge).toHaveText("Violated");
  const reason = page.locator('[data-testid="view-run-image"] .graph-inspector-reason');
  await expect(reason).toContainText(OPEN_BUG);

  // The Changes overlay (run edits highlighted on the map) belongs to the
  // plugin; the OSS scenario ends at the spec-level traceability check.
}

/**
 * @implements CON-125 — the «Uncovered» toggle shows the coverage report's
 * uncovered count and, switched on, keeps exactly those nodes; no "hole".
 */
test("trace map uncovered count equals live coverage report @trace-map-uncovered", async ({ page }) => {
  await openElementViewByUrl(page, { elementId: "MOD-1", time: "run", media: "image", view: "lifecycle" });
  const nodes = page.locator('[data-testid="view-run-image"] .react-flow__node');
  await expect(nodes.first()).toBeVisible();

  const toggle = page.getByRole("button", { name: new RegExp(`^${uiLabel("graphOnlyUncovered")} \\d+$`) });
  await expect(toggle).toBeVisible();
  const text = (await toggle.innerText()).trim();
  expect(text.toLowerCase()).not.toContain("hole");
  const count = Number(text.match(/(\d+)$/)![1]);

  await toggle.click();
  // The start budget (WID-077) caps what is drawn; its total is the filtered set.
  await expect(page.getByTestId("trace-map-budget-counter")).toHaveText(new RegExp(`of ${count} nodes`));
});

/**
 * @implements CON-126 — the right panel on Design × Graph is the element card,
 * never the unavailable view card; an unavailable answer is one quiet line.
 */
test("Model quiet line is catalog text without buttons @trace-map-right-panel", async ({ page }) => {
  await openElementViewByUrl(page, { elementId: "MOD-1", time: "design", media: "image", view: "atlas" });
  await expect(page.getByTestId("canvas")).toBeVisible({ timeout: 30_000 });
  await expect(page.getByTestId("view-trace")).toHaveCount(0);

  const quiet = page.getByTestId("view-card-unavailable");
  if (await quiet.count()) {
    await expect(quiet.locator("button")).toHaveCount(0);
    await expect(quiet.locator("p")).toHaveCount(1);
  }
  await page.screenshot({ path: "test-results/trace-map-right-panel.png" });
});
