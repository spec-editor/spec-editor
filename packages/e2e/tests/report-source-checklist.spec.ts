import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { mcpCallTool, openView, step } from "./helpers.js";

/** The fixture's SRC-BUG-1 carries an analysis: MOD-1 to correct, one new element. */
const SOURCE = "SRC-BUG-1";

/** @implements WID-116 */
test("@report-table-only the table follows the filter row with no list or checklist above it", async ({ page }) => {
  await openView(page, "report", { element: SOURCE });
  const report = page.getByTestId("trace-report");
  await expect(report.locator(":scope > [data-testid=trace-report-bar] + table")).toBeVisible();
  // COM-014.apply_report_styles: the shared section heading precedes the filter row and the table.
  await expect(report.locator(":scope > *")).toHaveCount(3);
  await expect(report.locator(":scope > h3.report-section-title + [data-testid=trace-report-bar]")).toBeVisible();
  await expect(report.locator(".report-table")).toBeInViewport();
  await expect(page.locator('[data-testid="report-sources-list"]')).toHaveCount(0);
  await expect(page.locator('[data-testid="report-source-checklist"]')).toHaveCount(0);
  await step(page, null, "Report table immediately below the filters");
});

/** @implements CON-158 */
test("@report-source-counts-in-table source row shows its counts", async ({ page }) => {
  await openView(page, "report");
  const row = page.locator(`[data-testid="trace-report-row"][data-element-id="${SOURCE}"]`);
  const sources = page.locator('[data-testid="trace-report-group"][data-group-key="sources"] button[aria-expanded]');
  await sources.click();
  await expect(row).toHaveCount(0);
  await sources.click();
  const counts = row.locator('[data-testid="source-counts"]');
  await expect(counts).toHaveAttribute("data-ready", "0");
  await expect(counts).toHaveAttribute("data-new", "1");
  await expect(counts).toHaveAttribute("data-to-correct", "1");
  await expect(counts).toHaveAttribute("data-confirmed", /^\d+$/);
  await expect(page.getByTestId("report-sources-list")).toHaveCount(0);
  await step(page, null, "Per-source counts on the sources aspect row");
});

/** A source SRC-* and a source SRC-BUG-* both get a counts row: the sources aspect has no id-prefix rule. */
const PLAIN = "SRC-9159";

/** @implements CON-158 */
test("@report-source-counts-src-prefix SRC-* and SRC-BUG-* source rows both show counts", async ({ page, stand }) => {
  const seeded = await mcpCallTool(stand.mcpPort, "write_element", {
    intent: "create", id: PLAIN, aspect: "sources", element_type: "source",
    title: "Plain source with an analysis", content: "A source with an SRC-* id.", derived_from: [],
    attributes: { analysis: { document: { requirement_changes: [{ id: "MOD-1", title: "Checkout" }], violates: ["MOD-1"] } } },
  });
  expect(seeded).not.toMatch(/"status":\s*"error"/);
  try {
    await openView(page, "report");
    const report = page.getByTestId("trace-report");
    const sources = report.locator('[data-testid="trace-report-group"][data-group-key="sources"] button[aria-expanded]');
    await sources.click();
    await sources.click();
    await expect(sources).toHaveAttribute("aria-expanded", "true");
    for (const id of [PLAIN, SOURCE]) {
      const counts = report.locator(`[data-testid="trace-report-row"][data-element-id="${id}"] [data-testid="source-counts"]`);
      await expect(counts).toHaveAttribute("data-ready", /^\d+$/);
      await expect(counts).toHaveAttribute("data-to-correct", /^\d+$/);
      await expect(counts).toHaveAttribute("data-new", /^\d+$/);
      await expect(counts).toHaveAttribute("data-confirmed", /^\d+$/);
    }
    await expect(report.locator(`[data-testid="trace-report-row"][data-element-id="${PLAIN}"] [data-testid="source-counts"]`))
      .toHaveText(/0 ready · 1 to correct · 0 new · \d+ confirmed/);
    await expect(page.getByTestId("report-sources-list")).toHaveCount(0);
    await step(page, null, "SRC-* and SRC-BUG-* source rows with counts in Report");

    await report.locator(`[data-testid="trace-report-row"][data-element-id="${PLAIN}"]`).click();
    await expect(page).toHaveURL(new RegExp(`[?&]element=${PLAIN}(&|$)`));
    await expect(page.locator('[data-spec-id="WID-079"]').first()).toBeVisible();
    await expect(page.locator('.error-state, [role="alert"]:not(#__next-route-announcer__), .toast-error')).toHaveCount(0);
  } finally {
    await mcpCallTool(stand.mcpPort, "delete_element", { element_id: PLAIN, force: true });
  }
});

/** Older and dangling analyses both keep element counts on a leaf source row. */
const LEGACY = "SRC-BUG-9158";

for (const dangling of [false, true]) {
  /** @implements CON-158 */
  test(`${dangling ? "@report-source-counts-dangling a source with dangling coverage" : "@report-source-counts-legacy a source analysed before numbered points"} shows counts and no point rows`, async ({ page, stand }) => {
    const seeded = await mcpCallTool(stand.mcpPort, "write_element", {
      intent: "create", id: LEGACY, aspect: "sources", element_type: "source",
      title: "Legacy analysis without numbered points", content: "Analysed before numbered points.", derived_from: [],
      attributes: { analysis: {
        ...(dangling ? { source_points: { E1: "A numbered source point" } } : {}),
        document: {
          requirement_changes: [{ id: "MOD-1", title: "Checkout" }], violates: ["MOD-1"],
          ...(dangling ? { point_coverage: [{ point: "E1", change: "MOD-99999" }, { point: "E-missing", change: "MOD-1" }] } : {}),
        },
      } },
    });
    expect(seeded).not.toMatch(/"status":\s*"error"/);
    try {
      await openView(page, "report");
      const report = page.locator('[data-testid="trace-report"]');
      const sources = report.locator('[data-testid="trace-report-group"][data-group-key="sources"] button[aria-expanded]');
      const row = report.locator(`[data-testid="trace-report-row"][data-element-id="${LEGACY}"]`);
      await expect(row).toBeVisible();
      await sources.click();
      await expect(row).toHaveCount(0);
      await sources.click();
      await expect(sources).toHaveAttribute("aria-expanded", "true");

      const counts = row.locator('[data-testid="source-counts"]');
      await expect(counts).toHaveAttribute("data-ready", "0");
      await expect(counts).toHaveAttribute("data-to-correct", "1");
      await expect(counts).toHaveAttribute("data-new", "0");
      await expect(counts).toHaveText(/0 ready · 1 to correct · 0 new · \d+ confirmed/);
      // No point rows: the source row is a leaf, nothing is nested under it.
      await expect(report.locator(`[data-testid="trace-report-group"][data-group-key="${LEGACY}"]`)).toHaveCount(0);
      await expect(report.locator('[data-testid="source-checklist-row"]')).toHaveCount(0);
      await step(page, null, "Legacy source counts in Report");

      await row.click();
      await expect(page).toHaveURL(new RegExp(`[?&]element=${LEGACY}(&|$)`));
      await expect(page.locator('[data-spec-id="WID-079"]').first()).toBeVisible();
      await expect(page.locator('.error-state, [role="alert"]:not(#__next-route-announcer__), .toast-error')).toHaveCount(0);
    } finally {
      await mcpCallTool(stand.mcpPort, "delete_element", { element_id: LEGACY, force: true });
    }
  });
}

/** @implements CON-157 */
test("@source-card-checklist selected source card shows a row per point with marked elements", async ({ page }) => {
  await openView(page, "report");
  const report = page.getByTestId("trace-report");
  await report.locator(`[data-testid="trace-report-row"][data-element-id="${SOURCE}"]`).click();
  const card = page.locator('.panel-right [data-element-card="panel"]');
  const list = card.getByTestId("source-card-checklist");
  await expect(report.locator(".report-table")).toBeVisible();
  await expect(report.getByTestId("source-checklist-row")).toHaveCount(0);
  await expect(list.locator('[data-testid="source-checklist-row"]')).toHaveCount(2);
  await expect(list.locator('[data-testid="source-checklist-row"][data-point="E1"] [data-state="to correct"]')).toHaveCount(1);
  await expect(list.locator('[data-testid="source-checklist-row"][data-point="E2"] [data-state="new"]')).toHaveCount(1);
  await expect(list.locator('[data-testid="source-checklist-row"] li').first()).toContainText(/stage: .* · acceptance: /);
  await expect(page.locator('.error-state, [role="alert"]:not(#__next-route-announcer__), .toast-error')).toHaveCount(0);
  await step(page, null, "Selected source checklist in the right panel beside Report");
  await expect(page).toHaveURL(new RegExp(`[?&]element=${SOURCE}(&|$)`));
  await page.reload();
  await expect(report.locator(".report-table")).toBeVisible();
  await expect(list.locator('[data-testid="source-checklist-row"]')).toHaveCount(2);
  await list.locator('[data-testid="source-checklist-element"][data-element-id="MOD-1"] button').click();
  await expect(report.locator(".report-table")).toBeVisible();
  await expect(card.getByTestId("design-header-id")).toHaveText("MOD-1");
});
