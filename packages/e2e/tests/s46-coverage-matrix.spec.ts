import fs from "node:fs";
import path from "node:path";
import { expect, type Locator, type Page } from "@playwright/test";
import { test } from "./console-guard.js";
import { openView, readPorts, mcpCallTool } from "./helpers.js";

/**
 * S46 — coverage matrix of top-level requirements (WID-088) with cell
 * drill-down and 60-row paging (CON-026), in its only home: Design × Graph
 * Traces with nothing selected, under the aspect diagram.
 *
 * The stand gets 62 seeded top-level requirements: CM-REQ-00 has an
 * `@implements` place in the fixture project, the rest have none. The
 * traceability report (`coverage_divergence`) is the delivery plugin's; on an
 * OSS-only stand it answers `{error}`, and then this spec answers for it with
 * the report that plugin would return for the seeded elements.
 *
 * @implements WID-088, CON-026, CON-038
 */
const ROOT = '[data-spec-id="WID-088"]';
const COUNT = 62;
const IDS = Array.from({ length: COUNT }, (_, i) => `CM-REQ-${String(i).padStart(2, "0")}`);
const IMPLEMENTED = IDS[0];
const UNIMPLEMENTED = IDS[1];
const MEASURED = IDS[2];
const GAUGE = "CM-GAUGE-00";
const title = (id: string) => `Coverage seed ${id}`;
// The fixture's `local.yaml` declares `.code-repo` as its only code repo, and the
// shared annotation index reads the `@implements("<ID>")` form only.
const CODE_FILE = path.join(".code-repo", "cm_seed_impl.py");

/** MCP `tools/call` that fails on a refused write (`{status: "error"}`), not only on a transport error.
 * @implements REQ-213
 */
async function callTool(mcpPort: number, name: string, args: Record<string, unknown>): Promise<void> {
  const text = await mcpCallTool(mcpPort, name, args);
  if (/"status":\s*"error"/.test(text)) {
    throw new Error(`${name} failed: ${text}`);
  }
}

test.beforeAll(async () => {
  const { mcpPort, projectDir } = readPorts();
  fs.writeFileSync(path.join(projectDir, CODE_FILE), `# @implements("${IMPLEMENTED}")\n`);
  for (const id of IDS) {
    // A previous run that died before afterAll leaves its seeds behind; drop them first.
    await callTool(mcpPort, "delete_element", { element_id: id, force: true }).catch(() => {});
    await callTool(mcpPort, "write_element", {
      intent: "create",
      id,
      aspect: "non_functional",
      element_type: "requirement",
      title: title(id),
      status: "confirmed",
      derived_from: [],
    });
  }
  // A metric element measuring MEASURED fills that row's sensors cell.
  await callTool(mcpPort, "delete_element", { element_id: GAUGE, force: true }).catch(() => {});
  await callTool(mcpPort, "write_element", {
    intent: "create",
    id: GAUGE,
    aspect: "metrics",
    element_type: "gauge",
    title: "Coverage seed gauge",
    status: "confirmed",
    derived_from: [],
  });
  await callTool(mcpPort, "add_relationship", { source_id: GAUGE, rel_type: "measures", target_id: MEASURED });
});

test.afterAll(async () => {
  const { mcpPort, projectDir } = readPorts();
  fs.rmSync(path.join(projectDir, CODE_FILE), { force: true });
  await callTool(mcpPort, "delete_element", { element_id: GAUGE, force: true });
  for (const id of IDS) await callTool(mcpPort, "delete_element", { element_id: id, force: true });
});

// A `coverage_divergence` stand-in still awaiting `route.fetch` when the test ends must not fail it.
test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: "ignoreErrors" });
});

async function standInReportWhenAbsent(page: Page, reportReady: Promise<void> = Promise.resolve()) {
  await page.route("**/mcp", async (route) => {
    const body = route.request().postDataJSON() as { params?: { name?: string } } | null;
    if (body?.params?.name !== "coverage_divergence") return route.continue();
    await reportReady;
    const res = await route.fetch();
    const json = await res.json();
    const text = json?.result?.content?.[0]?.text ?? "{}";
    if (!("error" in JSON.parse(text))) return route.fulfill({ response: res, json });
    const report = {
      dead_paths: {},
      confirmed_without_implements: IDS.filter((id) => id !== IMPLEMENTED),
      dangling_implements: [],
      implements_share: {},
    };
    json.result.content[0].text = JSON.stringify(report);
    return route.fulfill({ response: res, json });
  });
}

/** Pages back to the first page, then forward until the row for `id` is visible. */
async function rowFor(root: Locator, id: string): Promise<Locator> {
  const prev = root.getByRole("button", { name: "Previous" });
  while ((await prev.count()) && (await prev.isEnabled())) await prev.click();
  const next = root.getByRole("button", { name: "Next" });
  for (;;) {
    const row = root.locator('[data-testid="coverage-matrix-row"]', { hasText: title(id) });
    if (await row.count()) return row;
    if (!(await next.count()) || !(await next.isEnabled())) throw new Error(`no matrix row for ${id}`);
    await next.click();
  }
}

const cellTexts = (row: Locator) => row.locator('[data-testid="coverage-matrix-cell"]').allInnerTexts();
const fill = (cell: Locator) => cell.evaluate((el) => getComputedStyle(el).backgroundColor);

test("S46 rows are visible within 2 seconds of opening the view @coverage-matrix @mcp-write-delete", async ({ page }) => {
  await standInReportWhenAbsent(page);
  await openView(page, "trace");
  await expect(page.locator(`${ROOT} [data-testid="coverage-matrix-row"]`).first()).toBeVisible({ timeout: 2_000 });
});

test("S46 coverage matrix rows, columns, colours, drill-down and paging @coverage-matrix @mcp-write-delete", async ({ page }, testInfo) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  let releaseReport!: () => void;
  await standInReportWhenAbsent(page, new Promise<void>((resolve) => { releaseReport = resolve; }));
  await openView(page, "trace");
  const root = page.locator(ROOT);
  await expect(root).toBeVisible({ timeout: 15_000 });
  const rows = root.locator('[data-testid="coverage-matrix-row"]');
  await expect(rows.first()).toBeVisible();
  await expect(rows.first().locator('[data-testid="coverage-matrix-cell"]').first()).toHaveAttribute("data-state", "loading");
  releaseReport();

  // Seven coverage columns next to the requirement column.
  const headers = await root.locator("thead th").allInnerTexts();
  expect(headers.slice(1).map((h) => h.trim().toLowerCase())).toEqual([
    "implemented",
    "tested",
    "acceptance passed",
    "open defects",
    "stale paths",
    "sensors",
    "alerts",
  ]);

  // At most 60 rows at once; paging reaches the rest — one row per top-level requirement.
  expect(await rows.count()).toBe(60);
  const seen = new Set<string>();
  const next = root.getByRole("button", { name: "Next" });
  for (;;) {
    for (const t of await rows.locator("td:first-child").allInnerTexts()) seen.add(t.trim());
    expect(await rows.count()).toBeLessThanOrEqual(60);
    if (!(await next.isEnabled())) break;
    await next.click();
  }
  for (const id of IDS) expect(seen.has(title(id)), `row for ${id}`).toBe(true);

  // Rows render while the report/criteria are still loading. Wait for their
  // values before reading colours or comparing a row across pages.
  const implRow = await rowFor(root, IMPLEMENTED);
  await expect(implRow.locator('[data-testid="coverage-matrix-cell"]').first()).toHaveText("1");
  await expect(implRow.locator('[data-state="loading"]')).toHaveCount(0);
  const implFill = await fill(implRow.locator('[data-testid="coverage-matrix-cell"]').first());
  const implCells = await cellTexts(implRow);
  const unimplRow = await rowFor(root, UNIMPLEMENTED);
  await expect(unimplRow.locator('[data-testid="coverage-matrix-cell"]').first()).toHaveText("0");
  // Implemented and unimplemented requirements differ in the first column's fill.
  const unimplFill = await fill(unimplRow.locator('[data-testid="coverage-matrix-cell"]').first());
  expect(implFill).not.toBe("rgba(0, 0, 0, 0)");
  expect(unimplFill).not.toBe("rgba(0, 0, 0, 0)");
  expect(implFill).not.toBe(unimplFill);

  // Paging does not change a row's cell values.
  expect(await cellTexts(await rowFor(root, IMPLEMENTED))).toEqual(implCells);

  // A count cell lists exactly that many elements.
  const countCell = (await rowFor(root, IMPLEMENTED)).locator('[data-testid="coverage-matrix-cell"]').first();
  const n = Number((await countCell.innerText()).trim());
  expect(n).toBeGreaterThan(0);
  await countCell.click();
  const popover = root.locator('[data-testid="coverage-matrix-drill"]');
  await expect(popover.locator("li")).toHaveCount(n);
  // CON-026: the drill-down stays visible outside the matrix's scrolling box,
  // including after the viewport shrinks, and does not change row selection.
  for (const viewport of [{ width: 1440, height: 900 }, { width: 640, height: 360 }]) {
    await page.setViewportSize(viewport);
    await expect(popover).toBeVisible();
    await expect(async () => {
      const box = (await popover.boundingBox())!;
      expect(box.x).toBeGreaterThanOrEqual(8);
      expect(box.y).toBeGreaterThanOrEqual(8);
      expect(box.x + box.width).toBeLessThanOrEqual(viewport.width - 8);
      expect(box.y + box.height).toBeLessThanOrEqual(viewport.height - 8);
    }).toPass();
  }
  await page.keyboard.press("Escape");
  await expect(popover).toBeHidden();
  await page.setViewportSize({ width: 1440, height: 900 });

  // A legend explains the colours.
  const swatches = root.locator('[data-testid="coverage-matrix-legend"] .aspect-treemap-swatch');
  expect(await swatches.count()).toBeGreaterThanOrEqual(3);

  await root.scrollIntoViewIfNeeded();
  await page.screenshot({ path: testInfo.outputPath("coverage-matrix-dark.png"), fullPage: true });

  // Clicking a row selects and opens that requirement.
  await (await rowFor(root, IMPLEMENTED)).locator("td").first().click();
  await expect(page).toHaveURL(new RegExp(`element=${IMPLEMENTED}`));
});

/** @implements CON-026 — a count cell's list is inside the viewport, its entry opens the element, Escape closes it. */
test("coverage cell drill-down opens an element @coverage-cell-drill @mcp-write-delete", async ({ page }, testInfo) => {
  const consoleErrors: string[] = [];
  page.on("console", (msg) => { if (msg.type() === "error") consoleErrors.push(msg.text()); });
  page.on("pageerror", (err) => consoleErrors.push(err.message));
  const viewport = { width: 1440, height: 900 };
  await page.setViewportSize(viewport);
  await standInReportWhenAbsent(page);
  await openView(page, "trace");
  expect(page.url()).toContain("time=design");
  expect(page.url()).toContain("media=image");
  expect(page.url()).toContain("view=trace");
  const root = page.locator(ROOT);
  await expect(root.locator('[data-testid="coverage-matrix-row"]').first()).toBeVisible({ timeout: 15_000 });

  const row = await rowFor(root, IMPLEMENTED);
  const countCell = row.locator('[data-testid="coverage-matrix-cell"]').first();
  await expect(countCell).toHaveText("1");
  expect(await countCell.evaluate((el) => getComputedStyle(el).cursor)).toBe("pointer");
  // A zero cell does not look clickable.
  const zeroCell = (await rowFor(root, UNIMPLEMENTED)).locator('[data-testid="coverage-matrix-cell"]').first();
  await expect(zeroCell).toHaveText("0");
  expect(await zeroCell.evaluate((el) => getComputedStyle(el).cursor)).not.toBe("pointer");

  const drill = root.locator('[data-testid="coverage-matrix-drill"]');
  const open = async () => {
    await (await rowFor(root, IMPLEMENTED)).locator('[data-testid="coverage-matrix-cell"]').first().click();
    await expect(drill).toBeVisible();
  };
  await open();
  // The list stays on screen whatever the row position, and is not a row selection.
  await expect(page).not.toHaveURL(new RegExp(`element=${IMPLEMENTED}`));
  await expect(async () => {
    const box = (await drill.boundingBox())!;
    expect(box.x).toBeGreaterThanOrEqual(0);
    expect(box.y).toBeGreaterThanOrEqual(0);
    expect(box.x + box.width).toBeLessThanOrEqual(viewport.width);
    expect(box.y + box.height).toBeLessThanOrEqual(viewport.height);
  }).toPass();
  const entry = drill.locator('[data-testid="coverage-matrix-drill-entry"]');
  await expect(entry).toHaveCount(1);
  await expect(entry).toContainText(IMPLEMENTED);
  await expect(entry).toContainText(title(IMPLEMENTED));
  await page.screenshot({ path: testInfo.outputPath("coverage-cell-drill.png") });

  await page.keyboard.press("Escape");
  await expect(drill).toBeHidden();

  await open();
  await entry.click();
  await expect(page).toHaveURL(new RegExp(`element=${IMPLEMENTED}`));
  await expect(drill).toBeHidden();

  expect(consoleErrors, "no console error").toEqual([]);
  await expect(page.locator('[role="alert"]:not(#__next-route-announcer__), .toast-error, [data-testid="error-toast"]')).toHaveCount(0);
});
