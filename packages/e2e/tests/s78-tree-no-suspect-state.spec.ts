import fs from "node:fs";
import path from "node:path";
import { expect, type Page } from "@playwright/test";
import { test } from "./console-guard.js";
import { mcpCallTool, openElementViewByUrl, openView, readPorts, selectFromElementTree, step } from "./helpers.js";

/**
 * S78 — suspect links are the analyst's work, not the human's (SRC-166): the
 * requirements tree shows no suspect state (no badge, toggle, filter or empty
 * state), the dashboard count of links awaiting re-verification — when shown —
 * is a plain number, and only the element card marks the suspect relationship.
 *
 * The fixture builder mints no suspect link, so the spec seeds one itself: two
 * modules, a `consists_of` link between them, then a change of the target.
 * (`depends_on` is no use here: `add_relationship` resolves the name to the
 * sources aspect's type first and refuses a module target.)
 *
 * @implements WID-063
 */
const SOURCE_ID = "MOD-963";
const TARGET_ID = "MOD-964";
const REL_TYPE = "consists_of";
const TREE = '[data-spec-id="WID-014"]';
const DASHBOARD = '[data-testid="validation-metrics-dashboard"]';
/** Any control asking the human to act on a suspect link. */
const CONFIRM_CONTROL = /confirm (all |suspect )*links?|re-?verify|review (suspect )?links?/i;

/** A refused write or link answers `status: error` without `isError`. */
async function seed(mcpPort: number, tool: string, args: Record<string, unknown>): Promise<void> {
  const text = await mcpCallTool(mcpPort, tool, args);
  if (/"status":\s*"error"/.test(text)) throw new Error(`seed ${tool} ${JSON.stringify(args)} refused: ${text}`);
}

async function write(mcpPort: number, args: Record<string, unknown>): Promise<void> {
  await seed(mcpPort, "write_element", { aspect: "modules", element_type: "module", derived_from: [], ...args });
}

test.beforeAll(async () => {
  const { mcpPort } = readPorts();
  await write(mcpPort, { intent: "create", id: SOURCE_ID, title: "Link origin module" });
  await write(mcpPort, { intent: "create", id: TARGET_ID, title: "Link end module" });
  await seed(mcpPort, "add_relationship", { source_id: SOURCE_ID, rel_type: REL_TYPE, target_id: TARGET_ID });
  await write(mcpPort, { intent: "update", id: TARGET_ID, title: "Link end module, renamed" });
  const list = JSON.parse(await mcpCallTool(mcpPort, "list_all_elements", { fields: "tree" })) as {
    elements: { id: string; has_suspect_relationships?: boolean }[];
  };
  const source = list.elements.find((e) => e.id === SOURCE_ID);
  if (!source?.has_suspect_relationships) throw new Error(`seed: ${SOURCE_ID} has no suspect link: ${JSON.stringify(source)}`);
});

test.afterAll(async () => {
  const { mcpPort } = readPorts();
  for (const id of [SOURCE_ID, TARGET_ID]) await mcpCallTool(mcpPort, "delete_element", { element_id: id, force: true });
});

/** The tree carries no suspect badge, toggle, filter, empty state or text. */
async function expectNoSuspectState(page: Page): Promise<void> {
  const tree = page.locator(TREE);
  await expect(tree).toBeVisible();
  await expect(tree.locator('[data-testid*="suspect"]')).toHaveCount(0);
  await expect(tree).not.toContainText(/suspect/i);
  expect(new URL(page.url()).searchParams.has("suspect")).toBe(false);
  await expect(page.getByRole("button", { name: CONFIRM_CONTROL })).toHaveCount(0);
}

/** Screenshot of the left element tree alone, attached to the report. */
async function treeShot(page: Page, name: string): Promise<void> {
  const info = test.info();
  const file = path.join(info.outputDir, `${name}.png`);
  await fs.promises.mkdir(info.outputDir, { recursive: true });
  await page.locator(TREE).screenshot({ path: file });
  await info.attach(name, { path: file, contentType: "image/png" });
}

test("S78 tree shows no suspect badge or toggle @tree-no-suspect-state @mcp-write-delete", async ({ page }) => {
  await openView(page, "diagram");
  await selectFromElementTree(page, SOURCE_ID);
  await expect(page.locator(`${TREE} .element-item[data-element-id="${SOURCE_ID}"]`)).toBeVisible();
  await expectNoSuspectState(page);
  await treeShot(page, "tree-no-suspect-state");
});

test("S78 suspect links: a count on the dashboard, a chip on the card, nothing to confirm @suspect-count-only @mcp-write-delete", async ({ page }) => {
  await openView(page, "diagram");
  const dash = page.locator(DASHBOARD);
  await expect(dash).toBeVisible();
  // The count is optional; when shown it is a plain number, not a control.
  const count = page.getByText(/links awaiting re-verification/i);
  for (const el of await count.all()) {
    await expect(el.locator("button, [role=button], a")).toHaveCount(0);
    expect(await el.evaluate((n) => !!n.closest("button, [role=button], a"))).toBe(false);
  }
  await expectNoSuspectState(page);
  await step(page, null, "suspect-dashboard", { description: "design × text dashboard" });

  // The tree next to a metric card's report.
  const card = page.locator('[data-testid="metric-card-orphans"]');
  if (!(await card.isVisible())) await page.getByRole("button", { name: "Metrics" }).click();
  await card.click();
  await expect(page.locator('[data-testid="detail-report-title"]')).toBeVisible();
  await expectNoSuspectState(page);
  await step(page, null, "suspect-tree-from-metric-card", { description: "tree opened from a metric card" });

  // The tree filtered by a heat-map cell.
  await openView(page, "diagram");
  const cell = page.locator(`${DASHBOARD} [data-spec-id="WID-060"] [data-testid^="coverage-cell-"][role="button"]`).first();
  await cell.click();
  await expect.poll(() => new URL(page.url()).searchParams.get("onlyAspect")).not.toBeNull();
  await expectNoSuspectState(page);
  await step(page, null, "suspect-tree-from-heat-map-cell", { description: "tree opened from a heat-map cell" });

  // The element card marks the suspect relationship and asks for nothing.
  await openElementViewByUrl(page, { elementId: SOURCE_ID, time: "design", media: "text", viewTestId: "element-design-text" });
  const cardRoot = page.locator('[data-testid="element-design-text"]').first();
  await expect(cardRoot.locator(`[data-role="${REL_TYPE}"] [data-testid="design-link-suspect"]`)).toHaveCount(1);
  await expect(page.getByRole("button", { name: CONFIRM_CONTROL })).toHaveCount(0);
  await expectNoSuspectState(page);
  await step(page, null, "suspect-element-card", { description: "element card with a suspect link" });
});
