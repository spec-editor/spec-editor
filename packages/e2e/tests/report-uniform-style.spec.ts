import { expect, type Locator, type Page } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl, openView, openWorkspace } from "./helpers.js";

/**
 * COM-014.apply_report_styles — Report, Observability, Run log, Workspace and
 * the element card draw their section headings, tables, filter controls and
 * buttons from the one shared report style set (globals.css), in the light
 * and the dark theme. Each view is opened, one of its controls is clicked,
 * and the computed styles are compared across views; every select and
 * checkbox sits inside the shared `.report-controls`, so none is an unstyled
 * browser control. Observability is a plugin view: it is checked whenever the
 * plugin registered it (the OSS-only stand has no such view).
 *
 * @implements COM-014
 * @implements SRC-1134 — deterministic computed styles and screenshots in both themes.
 */

const HEADING = ["fontSize", "fontWeight", "color"] as const;
const TABLE_HEAD = ["fontSize", "color", "backgroundColor"] as const;
const CONTROL = ["fontSize", "color", "backgroundColor", "borderTopColor", "borderTopWidth", "borderRadius"] as const;

type Styles = Record<string, string>;

async function styleOf(locator: Locator, keys: readonly string[]): Promise<Styles> {
  await expect(locator).toBeVisible();
  return locator.evaluate((el, ks) => {
    const cs = getComputedStyle(el) as unknown as Record<string, string>;
    return Object.fromEntries(ks.map((k) => [k, cs[k]]));
  }, [...keys]);
}

/** No select or checkbox of the view is a bare browser control. */
async function expectNoBareControls(root: Locator): Promise<void> {
  await expect(root.locator("select:not(.report-controls select)")).toHaveCount(0);
  await expect(root.locator('input[type="checkbox"]:not(.report-controls input)')).toHaveCount(0);
}

async function expectNoErrorToast(page: Page): Promise<void> {
  await expect(page.locator('[data-testid*="toast"][data-kind="error"]')).toHaveCount(0);
}

for (const theme of ["light", "dark"] as const) {
  test(`text reports share one heading, table and control style in ${theme} @report-uniform-style`, async ({ page }, testInfo) => {
    await page.setViewportSize({ width: 1280, height: 900 });
    await page.addInitScript((value) => localStorage.setItem("theme", value), theme);
    const headings: Record<string, Styles> = {};
    const tableHeads: Record<string, Styles> = {};
    const tableFonts: Record<string, string> = {};
    const controls: Record<string, Styles> = {};
    const buttons: Record<string, Styles> = {};
    const shot = async (name: string) =>
      testInfo.attach(`${name}-${theme}`, { body: await page.screenshot(), contentType: "image/png" });

    // Report
    await openView(page, "report");
    await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
    const report = page.getByTestId("trace-report");
    await expect(report.locator("table[style], thead[style], tbody[style], tr[style], th[style], td[style]")).toHaveCount(0);
    headings.report = await styleOf(report.locator(".report-section-title").first(), HEADING);
    tableHeads.report = await styleOf(report.locator(".report-table thead th").first(), TABLE_HEAD);
    tableFonts.report = (await styleOf(report.locator(".report-table"), ["fontSize"])).fontSize;
    controls.report = await styleOf(report.locator(".report-controls select").first(), CONTROL);
    buttons.report = await styleOf(report.locator(".report-button").first(), CONTROL);
    await expectNoBareControls(report);
    await report.getByLabel("Open defects").click();
    await expect(report.getByTestId("report-chip")).toHaveCount(1);
    await expectNoErrorToast(page);
    await shot("report");
    const viewIds = await page.evaluate(() =>
      [...(window as unknown as { __specEditor: { api: { getRegisteredViewIds(): string[] } } }).__specEditor.api.getRegisteredViewIds()],
    );

    // Observability (plugin view)
    if (viewIds.includes("observability")) {
      await openElementViewByUrl(page, { time: "design", media: "dynamic", view: "observability", viewTestId: "view-observability" });
      const ops = page.getByTestId("view-observability");
      headings.observability = await styleOf(ops.locator(".report-section-title").first(), HEADING);
      tableHeads.observability = await styleOf(ops.locator(".report-table thead th").first(), TABLE_HEAD);
      tableFonts.observability = (await styleOf(ops.locator(".report-table").first(), ["fontSize"])).fontSize;
      await expectNoBareControls(ops);
      await ops.locator(".aspect-chips button").first().click();
      await expectNoErrorToast(page);
      await shot("observability");
    } else {
      testInfo.annotations.push({ type: "note", description: "observability view not registered (OSS-only stand)" });
    }

    // Run log
    await openElementViewByUrl(page, { elementId: "MOD-1", time: "run", media: "text", viewTestId: "run-text-log" });
    const log = page.getByTestId("run-text-log");
    controls.runLog = await styleOf(log.getByTestId("run-text-log-filter-level"), CONTROL);
    const logInput = await styleOf(log.getByTestId("run-text-log-filter-event"), CONTROL);
    expect(logInput, "run log input matches its select").toEqual(controls.runLog);
    await expectNoBareControls(log);
    await log.getByTestId("run-text-log-heartbeats").click();
    await expectNoErrorToast(page);
    await shot("run-log");

    // Workspace
    await openWorkspace(page, "files");
    const workspace = page.getByTestId("view-workspace");
    buttons.workspace = await styleOf(workspace.getByTestId("files-panel-refresh"), CONTROL);
    await expectNoBareControls(workspace.getByTestId("workspace-panel-files"));
    await workspace.getByTestId("files-panel-refresh").click();
    await expectNoErrorToast(page);
    await shot("workspace");

    // Element card with its lineage column
    await openView(page, "diagram", { element: "MOD-1" });
    const lineage = page.getByTestId("lineage-panel");
    headings.card = await styleOf(lineage.locator(".report-section-title").first(), HEADING);
    const attributes = page.getByTestId("design-attributes-table");
    if (await attributes.count()) tableFonts.card = (await styleOf(attributes, ["fontSize"])).fontSize;
    await expectNoBareControls(page.getByTestId("element-design-text"));
    await expectNoErrorToast(page);
    await shot("element-card");

    const same = (label: string, byView: Record<string, unknown>) => {
      const [first, ...rest] = Object.entries(byView);
      for (const [view, value] of rest) expect(value, `${label}: ${view} vs ${first[0]}`).toEqual(first[1]);
    };
    same("section heading", headings);
    same("table header band", tableHeads);
    same("table font size", tableFonts);
    same("filter control", controls);
    same("button", buttons);
    expect(Object.keys(headings).length, "views with a shared heading").toBeGreaterThanOrEqual(2);
  });
}
