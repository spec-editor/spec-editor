import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { openView, readPorts, mcpCallTool } from "./helpers.js";

/**
 * S61 — on a fixture aspect whose coverage and completeness differ, the
 * dashboard's Completeness is its own figure (CON-032), not the heat-map
 * coverage.
 *
 * The fixture's `modules` aspect holds MOD-1, a confirmed element with no
 * acceptance criterion: coverage 100 %, completeness 0 %.
 *
 * @implements CON-032
 */
const ASPECT = "modules";

/** @implements REQ-213 — read through the fixture-scoped MCP client. */
async function callTool<T>(name: string, args: Record<string, unknown>): Promise<T> {
  return JSON.parse(await mcpCallTool(readPorts().mcpPort, name, args)) as T;
}

test("S61 dashboard completeness differs from coverage @dashboard-completeness-distinct", async ({ page }) => {
  await openView(page, "diagram");
  await page.locator(`[data-spec-id="WID-014"] [data-testid="tree-aspect-${ASPECT}"]`).click();
  const dash = page.locator('[data-spec-id="CON-032"]');
  await expect(dash).toBeVisible();

  // Expected completeness from the model itself: elements with at least one
  // criterion whose criteria all passed their last verify.
  const list = await callTool<{ elements: { id: string; aspect: string }[] }>("list_all_elements", {});
  const ids = list.elements.filter((e) => e.aspect === ASPECT).map((e) => e.id);
  const attrs = await callTool<{ attributes: Record<string, { acceptance?: { id: string }[] }> }>(
    "element_attributes",
    { element_ids: ids },
  );
  let passing = 0;
  let records = 0;
  for (const id of ids) {
    const view = await callTool<{ own?: { verify?: { criterion: string; result: string }[] } }>("element_view", {
      element_id: id,
      time: "design-time",
      media: "text",
    });
    const verify = view.own?.verify ?? [];
    if (verify.length > 0) records++;
    const criteria = (attrs.attributes[id]?.acceptance ?? []).map((a) => a.id);
    if (criteria.length === 0) continue;
    const res = new Map(verify.map((r) => [r.criterion, r.result]));
    if (criteria.every((c) => res.get(c) === "passed")) passing++;
  }
  // CON-060: an aspect with no verify records shows — rather than 0 %.
  const expected = records === 0 ? "—" : `${Math.round((passing / ids.length) * 100)}%`;

  const completeness = dash.locator('[data-testid="aspect-verified-design"]');
  await expect(completeness).toHaveText(expected);
  const coverage = (await page.locator(`[data-testid="coverage-cell-${ASPECT}"]`).textContent())?.trim();
  expect(coverage).toMatch(/\d+%/);
  expect(coverage).not.toBe(expected);
});
