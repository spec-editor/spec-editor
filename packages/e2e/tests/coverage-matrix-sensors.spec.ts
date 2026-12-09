import { expect, type Locator, type Page } from "@playwright/test";
import { test } from "./console-guard.js";
import { openView, readPorts, mcpCallTool } from "./helpers.js";

/**
 * The coverage matrix (WID-088) has seven coverage columns: the last two are
 * the sensors (gauges) and alerts counted through `measures` on the row's
 * requirement leaves. A requirement measured by a metric element has a
 * non-empty sensors cell, and clicking it lists the counted elements.
 *
 * @implements CON-038
 */
const ROOT = '[data-spec-id="WID-088"]';
const REQ = "CMS-REQ-00";
const GAUGE = "CMS-GAUGE-00";
const REQ_TITLE = `Sensors seed ${REQ}`;
const SENSORS_CELL = 5; // after implemented, tested, acceptance passed, open defects, stale paths

async function callTool(mcpPort: number, name: string, args: Record<string, unknown>): Promise<void> {
  const text = await mcpCallTool(mcpPort, name, args);
  if (/"status":\s*"error"/.test(text)) throw new Error(`${name} failed: ${text}`);
}

test.beforeAll(async () => {
  const { mcpPort } = readPorts();
  await callTool(mcpPort, "delete_element", { element_id: GAUGE, force: true }).catch(() => {});
  await callTool(mcpPort, "delete_element", { element_id: REQ, force: true }).catch(() => {});
  await callTool(mcpPort, "write_element", {
    intent: "create", id: REQ, aspect: "non_functional", element_type: "requirement",
    title: REQ_TITLE, status: "confirmed", derived_from: [],
  });
  await callTool(mcpPort, "write_element", {
    intent: "create", id: GAUGE, aspect: "metrics", element_type: "gauge",
    title: "Sensors seed gauge", status: "confirmed", derived_from: [],
  });
  await callTool(mcpPort, "add_relationship", { source_id: GAUGE, rel_type: "measures", target_id: REQ });
});

test.afterAll(async () => {
  const { mcpPort } = readPorts();
  await callTool(mcpPort, "delete_element", { element_id: GAUGE, force: true });
  await callTool(mcpPort, "delete_element", { element_id: REQ, force: true });
});

test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: "ignoreErrors" });
});

/** The traceability report is the delivery plugin's; on an OSS-only stand it answers `{error}`, so answer with an empty report. */
async function standInReportWhenAbsent(page: Page) {
  await page.route("**/mcp", async (route) => {
    const body = route.request().postDataJSON() as { params?: { name?: string } } | null;
    if (body?.params?.name !== "coverage_divergence") return route.continue();
    const res = await route.fetch();
    const json = await res.json();
    const text = json?.result?.content?.[0]?.text ?? "{}";
    if (!("error" in JSON.parse(text))) return route.fulfill({ response: res, json });
    json.result.content[0].text = JSON.stringify({
      dead_paths: {}, confirmed_without_implements: [], dangling_implements: [], implements_share: {},
    });
    return route.fulfill({ response: res, json });
  });
}

async function rowFor(root: Locator, title: string): Promise<Locator> {
  const prev = root.getByRole("button", { name: "Previous" });
  while ((await prev.count()) && (await prev.isEnabled())) await prev.click();
  const next = root.getByRole("button", { name: "Next" });
  for (;;) {
    const row = root.locator('[data-testid="coverage-matrix-row"]', { hasText: title });
    if (await row.count()) return row;
    if (!(await next.count()) || !(await next.isEnabled())) throw new Error(`no matrix row for ${title}`);
    await next.click();
  }
}

test("coverage matrix sensors and alerts columns @coverage-matrix-sensors @mcp-write-delete", async ({ page }, testInfo) => {
  const consoleErrors: string[] = [];
  page.on("console", (msg) => { if (msg.type() === "error") consoleErrors.push(msg.text()); });
  page.on("pageerror", (err) => consoleErrors.push(err.message));
  await page.setViewportSize({ width: 1440, height: 900 });
  await standInReportWhenAbsent(page);
  await openView(page, "trace");
  const root = page.locator(ROOT);
  await expect(root.locator('[data-testid="coverage-matrix-row"]').first()).toBeVisible({ timeout: 15_000 });

  // Seven coverage columns next to the requirement column; the last two are sensors and alerts.
  const headers = (await root.locator("thead th").allInnerTexts()).map((h) => h.trim().toLowerCase());
  expect(headers.slice(1)).toHaveLength(7);
  expect(headers.slice(-2)).toEqual(["sensors", "alerts"]);

  // The requirement measured by the gauge has a non-empty sensors cell.
  const row = await rowFor(root, REQ_TITLE);
  const sensors = row.locator('[data-testid="coverage-matrix-cell"]').nth(SENSORS_CELL);
  await expect(sensors).toHaveText(/^\s*[1-9]\d*\s*$/);
  const n = Number((await sensors.innerText()).trim());

  // Clicking the cell lists the counted elements: the gauge that measures the requirement.
  await sensors.click();
  const items = root.locator('[data-testid="coverage-matrix-drill"] li');
  await expect(items).toHaveCount(n);
  await expect(items.filter({ hasText: GAUGE })).toHaveCount(1);

  await root.scrollIntoViewIfNeeded();
  const shot = "test-results/coverage-matrix-sensors.png"; // the path CON-038 AC-10 reads, under packages/e2e
  await page.screenshot({ path: shot, fullPage: true });
  await testInfo.attach("coverage-matrix-sensors", { path: shot, contentType: "image/png" });

  expect(consoleErrors, "no console error").toEqual([]);
  await expect(page.locator('[role="alert"]:not(#__next-route-announcer__), .toast-error, [data-testid="error-toast"]')).toHaveCount(0);
});

/**
 * The matrix with its seven columns and a non-empty sensors cell is saved as
 * the reference screenshot the vision check of CON-038 AC-13 reads.
 *
 * @implements CON-038
 */
test("coverage matrix sensors screenshot @coverage-matrix-sensors-screenshot @mcp-write-delete", async ({ page }, testInfo) => {
  const consoleErrors: string[] = [];
  page.on("console", (msg) => { if (msg.type() === "error") consoleErrors.push(msg.text()); });
  page.on("pageerror", (err) => consoleErrors.push(err.message));
  await page.setViewportSize({ width: 1440, height: 900 });
  await standInReportWhenAbsent(page);
  await openView(page, "trace");
  const root = page.locator(ROOT);
  await expect(root.locator('[data-testid="coverage-matrix-row"]').first()).toBeVisible({ timeout: 15_000 });

  const headers = (await root.locator("thead th").allInnerTexts()).map((h) => h.trim().toLowerCase());
  expect(headers.slice(1)).toHaveLength(7);
  expect(headers.slice(-2)).toEqual(["sensors", "alerts"]);

  const row = await rowFor(root, REQ_TITLE);
  const sensors = row.locator('[data-testid="coverage-matrix-cell"]').nth(SENSORS_CELL);
  await expect(sensors).toHaveText(/^\s*[1-9]\d*\s*$/);

  await row.scrollIntoViewIfNeeded();
  const shot = "test-results/coverage-matrix-sensors-screenshot.png"; // under packages/e2e
  await root.screenshot({ path: shot });
  await testInfo.attach("coverage-matrix-sensors-screenshot", { path: shot, contentType: "image/png" });

  expect(consoleErrors, "no console error").toEqual([]);
  await expect(page.locator('[role="alert"]:not(#__next-route-announcer__), .toast-error, [data-testid="error-toast"]')).toHaveCount(0);
});
