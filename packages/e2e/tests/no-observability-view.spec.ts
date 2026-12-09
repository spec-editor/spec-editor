import { expect, type Locator } from "@playwright/test";
import { test } from "./console-guard.js";
import { OSS_ELEMENT_VIEW_AXES, mcpCallTool, openElementViewByUrl, readPorts } from "./helpers.js";

/**
 * SRC-BUG-1376 E2 — the separate Observability view (SCR-012, deprecated) is
 * gone: no time × media cell of the axis matrix (WID-012) offers it, and the
 * sensors and alerts it used to count are columns of the coverage matrix
 * (CON-038). The coverage matrix (WID-088) is merged into design × image,
 * Graph Traces (see coverage-matrix-placement). A sensors or alerts cell counts
 * the gauges or alerts per `measures` link to a requirement leaf under the row,
 * is coloured by the scale of the other count cells and lists what it counts.
 *
 * @implements CON-038
 */
const ERROR_UI = '[role="alert"]:not(#__next-route-announcer__), .toast-error, [data-testid="error-toast"]';

// MEASURED has two leaves; nothing measures UNMEASURED.
const MEASURED = "NOV-REQ-00";
const LEAF_A = "NOV-REQ-01";
const LEAF_B = "NOV-REQ-02";
const UNMEASURED = "NOV-REQ-03";
const GAUGE_BOTH = "NOV-GAUGE-00"; // measures both leaves: counted once per leaf
const GAUGE_ONE = "NOV-GAUGE-01";
const GAUGE_TOP = "NOV-GAUGE-02"; // measures the non-leaf row requirement: not counted
const EVENT = "NOV-EVENT-00";
const DASHBOARD = "NOV-DASH-00";
const ALERT = "NOV-ALERT-00";
const title = (id: string) => `No observability seed ${id}`;
/** Parents before children; an alert needs the gauge → event → dashboard chain above it. */
const SEEDS: Array<[id: string, elementType: string, parent?: string]> = [
  [MEASURED, "requirement"],
  [LEAF_A, "requirement", MEASURED],
  [LEAF_B, "requirement", MEASURED],
  [UNMEASURED, "requirement"],
  [GAUGE_BOTH, "gauge"],
  [GAUGE_ONE, "gauge"],
  [GAUGE_TOP, "gauge"],
  [EVENT, "event", GAUGE_TOP],
  [DASHBOARD, "dashboard", EVENT],
  [ALERT, "alert", DASHBOARD],
];
const MEASURES = [
  [GAUGE_BOTH, LEAF_A],
  [GAUGE_BOTH, LEAF_B],
  [GAUGE_ONE, LEAF_B],
  [GAUGE_TOP, MEASURED],
  [ALERT, LEAF_A],
];
// Cell order after the requirement column.
const TESTED = 1;
const OPEN_DEFECTS = 3;
const SENSORS = 5;
const ALERTS = 6;

/** MCP `tools/call` that fails on a refused write (`{status: "error"}`), not only on a transport error. */
async function callTool(name: string, args: Record<string, unknown>): Promise<void> {
  const text = await mcpCallTool(readPorts().mcpPort, name, args);
  if (/"status":\s*"error"/.test(text)) throw new Error(`${name} failed: ${text}`);
}

/** Children first; an id that is already absent does not stop the others. */
async function dropLeftovers(): Promise<void> {
  for (const [id] of [...SEEDS].reverse()) await callTool("delete_element", { element_id: id, force: true }).catch(() => {});
}

test.beforeAll(async () => {
  // A previous run that died before afterAll leaves its seeds behind.
  await dropLeftovers();
  for (const [id, elementType, parent] of SEEDS) {
    await callTool("write_element", {
      intent: "create",
      id,
      aspect: elementType === "requirement" ? "non_functional" : "metrics",
      element_type: elementType,
      title: title(id),
      status: "confirmed",
      derived_from: [],
      ...(parent ? { parent } : {}),
    });
  }
  for (const [source_id, target_id] of MEASURES) {
    await callTool("add_relationship", { source_id, rel_type: "measures", target_id });
  }
});

test.afterAll(async () => {
  for (const [id] of [...SEEDS].reverse()) await callTool("delete_element", { element_id: id, force: true });
});

/** The matrix row of a seeded requirement, found from the first page on. */
async function rowFor(matrix: Locator, id: string): Promise<Locator> {
  const prev = matrix.getByRole("button", { name: "Previous" });
  while ((await prev.count()) && (await prev.isEnabled())) await prev.click();
  const next = matrix.getByRole("button", { name: "Next" });
  for (;;) {
    const row = matrix.getByTestId("coverage-matrix-row").filter({ hasText: title(id) });
    if (await row.count()) return row;
    if (!(await next.count()) || !(await next.isEnabled())) throw new Error(`no matrix row for ${id}`);
    await next.click();
  }
}

const background = (cell: Locator) => cell.evaluate((el) => getComputedStyle(el).backgroundColor);

test("no observability view @no-observability-view @mcp-write-delete", async ({ page }, testInfo) => {
  // Seven full page loads (six axis cells + the trace view); the config's 60 s budget is for one.
  test.setTimeout(240_000);
  await page.setViewportSize({ width: 1440, height: 900 });
  const consoleErrors: string[] = [];
  page.on("console", (msg) => {
    if (msg.type() === "error") consoleErrors.push(msg.text());
  });
  page.on("pageerror", (err) => consoleErrors.push(err.message));

  const matrix = page.locator('[data-spec-id="WID-012"]');
  for (const { time, media } of OSS_ELEMENT_VIEW_AXES) {
    await openElementViewByUrl(page, { time, media });
    const menu = matrix.getByTestId("axis-switcher-view");
    await expect(menu.getByRole("tab").first(), `${time} × ${media} menu`).toBeVisible();
    await expect(menu.getByTestId("axis-view-observability"), `${time} × ${media}`).toHaveCount(0);
    await expect(menu.getByRole("tab", { name: /observability/i }), `${time} × ${media}`).toHaveCount(0);
    // The label sizers list every registered view, so no cell can reach one either.
    expect((await menu.locator(".axis-cell-sizer").allInnerTexts()).filter((t) => /observability/i.test(t))).toEqual([]);
    await expect(page.locator('[data-testid="view-observability"], .observability-view')).toHaveCount(0);
  }

  // The route ?view=observability no longer opens a view.
  await openElementViewByUrl(page, { time: "design", media: "image", view: "observability" });
  await expect(page.locator('[data-testid="view-observability"], .observability-view')).toHaveCount(0);
  await expect(page.getByRole("heading", { name: /observability/i })).toHaveCount(0);

  await openElementViewByUrl(page, { time: "design", media: "image", view: "trace", viewTestId: "view-trace" });
  const coverage = page.getByTestId("view-trace").locator('[data-spec-id="WID-088"]');
  await expect(coverage).toBeVisible({ timeout: 30_000 });
  const headers = (await coverage.locator("thead th").allInnerTexts()).map((h) => h.trim().toLowerCase());
  expect(headers).toContain("sensors");
  expect(headers).toContain("alerts");

  // Each cell sums the `measures` links to the row's leaves, has the colour of the
  // other count cells, and a click lists exactly the counted elements.
  const measured = (await rowFor(coverage, MEASURED)).getByTestId("coverage-matrix-cell");
  await expect(measured.nth(OPEN_DEFECTS)).toHaveClass(/\bhealth-ok\b/); // no defects: good
  const okColour = await background(measured.nth(OPEN_DEFECTS));
  const drill = coverage.getByTestId("coverage-matrix-drill");
  for (const { column, name, counted } of [
    { column: SENSORS, name: "sensors", counted: [GAUGE_BOTH, GAUGE_BOTH, GAUGE_ONE] },
    { column: ALERTS, name: "alerts", counted: [ALERT] },
  ]) {
    const cell = measured.nth(column);
    await expect(cell, name).toHaveText(String(counted.length));
    await expect(cell, name).toHaveClass(/\bhealth-ok\b/);
    expect(await background(cell), name).toBe(okColour);
    await cell.click();
    const listed = drill.getByTestId("coverage-matrix-drill-entry").locator("code");
    await expect(listed, name).toHaveCount(counted.length);
    expect((await listed.allInnerTexts()).sort(), name).toEqual(counted);
    await drill.getByRole("button", { name: "Close" }).click();
    await expect(drill, name).toHaveCount(0);
  }
  const unmeasured = (await rowFor(coverage, UNMEASURED)).getByTestId("coverage-matrix-cell");
  await expect(unmeasured.nth(TESTED)).toHaveClass(/\bhealth-hole\b/); // no criteria: missing
  const holeColour = await background(unmeasured.nth(TESTED));
  expect(holeColour).not.toBe(okColour);
  for (const column of [SENSORS, ALERTS]) {
    await expect(unmeasured.nth(column)).toHaveText("0");
    await expect(unmeasured.nth(column)).toHaveClass(/\bhealth-hole\b/);
    expect(await background(unmeasured.nth(column))).toBe(holeColour);
  }

  await expect(page.locator(ERROR_UI)).toHaveCount(0);
  await testInfo.attach("coverage-matrix-sensors-alerts", { body: await page.screenshot(), contentType: "image/png" });
  expect(consoleErrors).toEqual([]);
});
