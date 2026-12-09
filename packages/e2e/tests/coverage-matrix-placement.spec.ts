import { expect, type Locator, type Page } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl, readPorts, mcpCallTool } from "./helpers.js";

/**
 * The coverage matrix lives in Design × Graph Traces and nowhere else (not in
 * Run × Graph, not in Design × Text), and its «implemented» cells match the
 * traceability report (`coverage_divergence`). The report is stubbed at the MCP
 * call, so the expected values are deterministic.
 *
 * @implements WID-088
 */
const MATRIX = '[data-testid="coverage-workspace"], [data-testid="coverage-matrix"], [data-spec-id="WID-088"]';

/** The «implemented» cell of a seed's row, paging the matrix until that row shows. */
async function implementedCell(matrix: Locator, id: string): Promise<Locator> {
  const prev = matrix.getByRole("button", { name: "Previous" });
  while ((await prev.count()) && (await prev.isEnabled())) await prev.click();
  const next = matrix.getByRole("button", { name: "Next" });
  for (;;) {
    const row = matrix.getByTestId("coverage-matrix-row").filter({ hasText: `Seed ${id}` });
    if (await row.count()) return row.getByTestId("coverage-matrix-cell").first();
    if (!(await next.count()) || !(await next.isEnabled())) throw new Error(`no matrix row for ${id}`);
    await next.click();
  }
}

async function stubReport(page: Page, report: Record<string, unknown>): Promise<void> {
  await page.route("**/mcp", async (route) => {
    const body = route.request().postDataJSON() as { id?: number; method?: string; params?: { name?: string } } | null;
    if (body?.method !== "tools/call" || body.params?.name !== "coverage_divergence") return route.continue();
    await route.fulfill({
      contentType: "application/json",
      body: JSON.stringify({ jsonrpc: "2.0", id: body.id, result: { content: [{ type: "text", text: JSON.stringify(report) }] } }),
    });
  });
}

const SEEDS = ["RT-REQ-00", "RT-REQ-01"];
const [missing, present] = SEEDS;

/** Two top-level requirements: the report lists the first without `@implements`.
 * @implements REQ-213
 */
test.beforeAll(async () => {
  const { mcpPort } = readPorts();
  for (const id of SEEDS) {
    await mcpCallTool(mcpPort, "delete_element", { element_id: id, force: true }).catch(() => {});
    const text = await mcpCallTool(mcpPort, "write_element", {
      intent: "create", id, aspect: "non_functional", element_type: "requirement",
      title: `Seed ${id}`, status: "confirmed", derived_from: [],
      attributes: { acceptance: [{ id: "AC-1", kind: "deterministic", command: "true", expected: "passes", needs_vision: false }] },
    });
    if (/"status":\s*"error"/.test(text)) throw new Error(`seed ${id} failed: ${text}`);
  }
});

test.afterAll(async () => {
  const { mcpPort } = readPorts();
  for (const id of SEEDS) await mcpCallTool(mcpPort, "delete_element", { element_id: id, force: true }).catch(() => {});
});

test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: "ignoreErrors" });
});

const ERROR_NOTICE = '.error-state, [role="alert"]:not(#__next-route-announcer__), .toast-error, [data-testid="error-toast"]';

test("coverage matrix is only in Design x Graph Traces and matches the traceability report @coverage-matrix-placement @coverage-table-single-home", async ({ page }, testInfo) => {
  test.setTimeout(120_000);
  const consoleErrors: string[] = [];
  page.on("console", (m) => m.type() === "error" && consoleErrors.push(m.text()));
  page.on("pageerror", (e) => consoleErrors.push(e.message));
  const shot = async (name: string) => {
    const path = testInfo.outputPath(`${name}.png`);
    await page.screenshot({ path });
    await testInfo.attach(name, { path, contentType: "image/png" });
  };
  await stubReport(page, { dead_paths: {}, confirmed_without_implements: [missing], dangling_implements: [], implements_share: {} });

  // Not in Run × Graph and not in Design × Text.
  await page.setViewportSize({ width: 1440, height: 900 });
  await openElementViewByUrl(page, { time: "run", media: "image", viewTestId: "view-run-image" });
  await expect(page.locator('[data-testid="run-confirmations"], [data-testid="run-confirmations-loading"]').first()).toBeVisible();
  await expect(page.locator(MATRIX)).toHaveCount(0);
  await expect(page.locator(ERROR_NOTICE)).toHaveCount(0);
  await shot("run-graph-trace");
  await openElementViewByUrl(page, { time: "design", media: "text" });
  await expect(page.locator(MATRIX)).toHaveCount(0);

  // In Design × Graph Traces with nothing selected, under the aspect diagram.
  await openElementViewByUrl(page, { time: "design", media: "image", view: "trace", viewTestId: "view-trace" });
  const matrix = page.getByTestId("view-trace").locator('[data-spec-id="WID-088"]');
  await expect(matrix.getByTestId("coverage-matrix-row").first()).toBeVisible({ timeout: 30_000 });

  // «implemented» is 0 for the requirement the report lists, 1 for one it does not.
  const absent = await implementedCell(matrix, missing);
  await expect(absent).toHaveText("0");
  await expect(absent).toHaveClass(/health-hole/);
  const implemented = await implementedCell(matrix, present);
  await expect(implemented).toHaveText("1");
  await expect(implemented).toHaveClass(/health-ok/);
  await expect(page.locator(ERROR_NOTICE)).toHaveCount(0);
  await implemented.scrollIntoViewIfNeeded();
  await shot("design-graph-traces");
  expect(consoleErrors, "no console error").toEqual([]);
});

test("coverage matrix has seven headers, a legend and tested / acceptance cells in the dark theme @coverage-matrix", async ({ page }, testInfo) => {
  test.setTimeout(120_000);
  await page.emulateMedia({ colorScheme: "dark" });
  await page.addInitScript(() => localStorage.setItem("theme", "dark"));
  await stubReport(page, { dead_paths: {}, confirmed_without_implements: [missing], dangling_implements: [], implements_share: {} });
  await page.setViewportSize({ width: 1440, height: 900 });
  await openElementViewByUrl(page, { time: "design", media: "image", view: "trace", viewTestId: "view-trace" });
  const matrix = page.getByTestId("view-trace").locator('[data-spec-id="WID-088"]');
  await expect(matrix.getByTestId("coverage-matrix-row").first()).toBeVisible({ timeout: 30_000 });

  const headers = (await matrix.locator("thead th").allInnerTexts()).map((h) => h.trim().toLowerCase());
  expect(headers.slice(1)).toEqual(["implemented", "tested", "acceptance passed", "open defects", "stale paths", "sensors", "alerts"]);
  await expect(matrix.getByTestId("coverage-matrix-legend")).toBeVisible();

  // Tested and acceptance passed are non-zero for the confirmed requirement with a criterion.
  // Page to the row once and wait for its criteria: a loading cell reads «…», not a count.
  const row = (await implementedCell(matrix, present)).locator("xpath=..");
  await expect(row.locator('[data-state="loading"]')).toHaveCount(0, { timeout: 15_000 });
  const cell = (n: number) => row.getByTestId("coverage-matrix-cell").nth(n);
  await expect(cell(1)).toHaveAttribute("data-state", "ok");
  await expect(cell(2)).toHaveAttribute("data-state", "ok");
  expect(Number((await cell(1).innerText()).trim())).toBeGreaterThan(0);
  expect(Number((await cell(2).innerText()).trim())).toBeGreaterThan(0);

  await matrix.scrollIntoViewIfNeeded();
  const path = testInfo.outputPath("coverage-matrix-dark.png");
  await page.screenshot({ path });
  await testInfo.attach("coverage-matrix-dark", { path, contentType: "image/png" });
});
