import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { mcpCallTool, openElementViewByUrl, readPorts, step } from "./helpers.js";

/**
 * Trace report table (WID-116): the hierarchical report lives in
 * design × text (the `report` view), not in design × image, where the atlas
 * is shown. Light and dark at 1280 px; a row click opens the element card.
 *
 * @implements WID-116
 */
for (const theme of ["light", "dark"] as const) {
  test(`trace report table opens in design × text and not in design × image, ${theme} @trace-report-table`, async ({ page }) => {
    await page.setViewportSize({ width: 1280, height: 900 });
    await page.addInitScript((t) => localStorage.setItem("theme", t), theme);

    await openElementViewByUrl(page, { time: "design", media: "image" });
    await expect(page.locator('[data-testid="trace-report"]')).toHaveCount(0);

    await openElementViewByUrl(page, { time: "design", media: "text", view: "report", viewTestId: "view-text-report" });
    await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
    const report = page.locator('[data-spec-id="WID-116"] [data-testid="trace-report"]');
    await expect(report).toBeVisible();
    const row = report.locator('[data-testid="trace-report-row"]').first();
    await expect(row).toBeVisible();
    await step(page, null, `Trace report table ${theme}`);

    const id = await row.getAttribute("data-element-id");
    expect(id).toBeTruthy();
    await row.click();
    await expect(page).toHaveURL(new RegExp(`[?&]element=${id}(&|$)`));
    await expect(page.locator('[data-spec-id="WID-079"]').first()).toBeVisible();
  });
}

/**
 * WID-116#AC-4: Report in design × text at 1280 px, light and dark: aspect,
 * parent and element rows, the columns and the group roll-ups; a row click
 * opens that element's card; no error toast.
 *
 * @implements WID-116
 */
for (const theme of ["light", "dark"] as const) {
  test(`report table shows aspect, parent and element rows with roll-ups, ${theme} @trace-report-table-themes`, async ({ page }) => {
    await page.setViewportSize({ width: 1280, height: 900 });
    await page.addInitScript((t) => localStorage.setItem("theme", t), theme);
    await openElementViewByUrl(page, { time: "design", media: "text", view: "report", viewTestId: "view-text-report" });
    await expect(page.locator("html")).toHaveAttribute("data-theme", theme);

    const report = page.locator('[data-spec-id="WID-116"][data-testid="trace-report"]');
    await expect(report).toBeVisible();
    const headers = report.locator(".report-table thead th");
    await expect(headers).toHaveText(["Element", "Status", "Delivery", "Open defects", "Implemented by", "Tested", "Suspect links", "Stale paths", "Age"]);

    // The fixture's HLS-006 (user_scenarios) is the parent of DSC-029…DSC-037.
    const aspect = report.locator('[data-testid="trace-report-group"][data-group-key="user_scenarios"]');
    const parent = report.locator('[data-testid="trace-report-group"][data-group-key="HLS-006"]');
    const row = report.locator('[data-testid="trace-report-row"][data-element-id="DSC-030"]');
    for (const group of [aspect, parent]) {
      await expect(group).toBeVisible();
      await expect(group).toContainText(/\d+ elements · \d+% released · \d+ open defects/);
    }
    await expect(row).toBeVisible();
    await step(page, null, `Report table ${theme}`);

    await row.click();
    await expect(page).toHaveURL(/[?&]element=DSC-030(&|$)/);
    await expect(page.locator('[data-spec-id="WID-079"]').first()).toBeVisible();
    await expect(page.locator('.error-state, [role="alert"]:not(#__next-route-announcer__), .toast-error')).toHaveCount(0);
  });
}

/**
 * CON-121#AC-1: the "only with open defects" filter shows exactly the
 * in-delivery bugs and no released bug. The fixture's SRC-BUG-1 is released
 * (its derived IMP-1 is confirmed); SRC-BUG-9121 is seeded without a derived
 * element, so it is still in delivery (analysis stage).
 *
 * @implements CON-121
 */
test("only-with-open-defects filter shows the in-delivery bugs and no released bug @trace-report-open-defects-filter", async ({ page }) => {
  const { mcpPort } = readPorts();
  const seeded = "SRC-BUG-9121";
  const created = await mcpCallTool(mcpPort, "write_element", {
    intent: "create", id: seeded, aspect: "sources", element_type: "source", title: "Open defect for the report filter", derived_from: [],
  });
  expect(created).not.toMatch(/"status":\s*"error"/);
  try {
    await page.setViewportSize({ width: 1280, height: 900 });
    await openElementViewByUrl(page, { time: "design", media: "text", view: "report", viewTestId: "view-text-report" });
    const report = page.locator('[data-spec-id="WID-116"][data-testid="trace-report"]');
    await expect(report).toBeVisible();
    const rows = report.locator('[data-testid="trace-report-row"]');
    await expect(rows.first()).toBeVisible();
    // Without the filter both bugs are listed.
    await expect(report.locator(`[data-testid="trace-report-row"][data-element-id="${seeded}"]`)).toHaveCount(1);
    await expect(report.locator('[data-testid="trace-report-row"][data-element-id="SRC-BUG-1"]')).toHaveCount(1);

    await report.getByLabel("Open defects").check();
    await expect(report.getByTestId("report-chip")).toHaveCount(1);
    await expect(report.locator(`[data-testid="trace-report-row"][data-element-id="${seeded}"]`)).toBeVisible();
    await expect(report.locator('[data-testid="trace-report-row"][data-element-id="SRC-BUG-1"]')).toHaveCount(0);
    // Every remaining row is a bug source.
    const ids = await rows.evaluateAll((els) => els.map((e) => e.getAttribute("data-element-id")));
    expect(ids.length).toBeGreaterThan(0);
    for (const id of ids) expect(id).toMatch(/^SRC-BUG-/);
    expect(ids).toContain(seeded);
    expect(ids).not.toContain("SRC-BUG-1");
  } finally {
    await mcpCallTool(mcpPort, "delete_element", { element_id: seeded, force: true });
  }
});
