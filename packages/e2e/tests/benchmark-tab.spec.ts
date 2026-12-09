import { spawnSync } from "node:child_process";
import path from "node:path";
import { expect, type Page, type Route } from "@playwright/test";
import { currentStand, pythonBin, REPO_ROOT, standPluginsPath } from "../stand.js";
import { test } from "./console-guard.js";
import { openView, readPorts, step } from "./helpers.js";

/**
 * Benchmark scorecard (COM-2118, operation show_benchmark_scorecard): the
 * scorecard is the Benchmark tab inside the Delivery view of Design × Dynamic,
 * next to the board — never a view of its own in the View tabs.
 *
 * The empty state is shown by answering the scorecard's one journal read with
 * no results (the plugin fixture journals some). The filled scorecard reads two
 * builds × two samples this spec journals itself, at recent times and under
 * build ids of its own, so the fixture's results never change its rows.
 *
 * @implements COM-2118
 * @implements REQ-407
 */
const RESULT_KIND = "benchmark/sample-result";
const ERROR_TOAST = '[role="alert"]:not(#__next-route-announcer__), .toast-error, [data-testid="error-toast"]';
const OLD_BUILD = "e2e-bench-1.0";
const NEW_BUILD = "e2e-bench-2.0";

/** Journals the results of two builds × two samples (no MCP tool writes one). */
function journalBenchmarkResults(projectDir: string): void {
  const now = Date.now();
  const rows = [
    [OLD_BUILD, new Date(now - 120_000).toISOString(), "BM-E2E-1", 0.42, 61.0, true],
    [OLD_BUILD, new Date(now - 120_000).toISOString(), "BM-E2E-2", 0.37, 48.5, true],
    [NEW_BUILD, new Date(now - 60_000).toISOString(), "BM-E2E-1", 0.58, 70.2, false],
    [NEW_BUILD, new Date(now - 60_000).toISOString(), "BM-E2E-2", 0.36, 47.1, true],
  ];
  const result = spawnSync(
    pythonBin(),
    [
      "-c",
      `
import json, sys
from src.journal.writer import JournalWriter
from src.tracing import bind_process_project
bind_process_project(sys.argv[1])
writer = JournalWriter(sys.argv[1])
for build, ts, sample, cost, elapsed, confirmed in json.loads(sys.argv[2]):
    writer.append(
        "${RESULT_KIND}",
        {"build_id": build, "sample_id": sample, "cost": cost, "elapsed_s": elapsed, "confirmed": confirmed},
        ts=ts,
    )
`,
      projectDir,
      JSON.stringify(rows),
    ],
    {
      cwd: REPO_ROOT,
      encoding: "utf8",
      timeout: 15_000,
      env: {
        ...process.env,
        SPEC_EDITOR_PROJECT: projectDir,
        SPEC_EDITOR_HOME: path.join(currentStand().runDir, "home"),
        SPEC_EDITOR_PLUGINS_PATH: standPluginsPath(currentStand().runDir),
        PYTHONDONTWRITEBYTECODE: "1",
      },
    },
  );
  expect(result.status, result.error?.message ?? result.stderr).toBe(0);
}

/** Answers the scorecard's journal read with no results. */
async function stubNoResults(page: Page): Promise<void> {
  await page.route("**/mcp", async (route: Route) => {
    let body: { id?: unknown; params?: { name?: string; arguments?: { kinds?: string[] } } } | undefined;
    try {
      body = route.request().postDataJSON();
    } catch {
      body = undefined;
    }
    if (body?.params?.name !== "journal_query" || !body.params.arguments?.kinds?.includes(RESULT_KIND)) return route.fallback();
    await route.fulfill({
      contentType: "application/json",
      json: {
        jsonrpc: "2.0",
        id: body.id,
        result: { content: [{ type: "text", text: JSON.stringify({ events: [], count: 0, last_seq: 0, truncated: false }) }] },
      },
    });
  });
}

/** Supplies title fields independently of the journal's build/sample keys. @implements REQ-407 */
async function stubBenchmarkTitles(page: Page, titles: [string, string][]): Promise<void> {
  await page.route("**/mcp", async (route) => {
    const body = route.request().postDataJSON();
    if (body.params?.name !== "list_all_elements") return route.fallback();
    const elements = titles.map(([id, title]) => ({
      id, title, element_type: "component", aspect: "design", status: "draft",
      parent: null, children: [], relationships: {}, tags: [],
    }));
    await route.fulfill({
      contentType: "application/json",
      json: {
        jsonrpc: "2.0", id: body.id,
        result: { content: [{ type: "text", text: JSON.stringify({ elements, total: elements.length }) }] },
      },
    });
  });
}

/** Checks visible text and accessible labels without rejecting internal DOM keys. @implements REQ-407 */
async function expectHumanLabels(page: Page): Promise<void> {
  const view = page.getByTestId("view-benchmark");
  const internalId = /\b(?:[A-Z][A-Z0-9]*-)+\d+\b/;
  await expect(view).not.toContainText(internalId);
  const labels = await page.locator('[data-testid="view-benchmark"], [data-testid="view-benchmark"] [title], [data-testid="view-benchmark"] [aria-label], [data-testid="delivery-tabs"] *').evaluateAll(
    (elements) => elements.flatMap((e) => [e.getAttribute("title") ?? "", e.getAttribute("aria-label") ?? ""]),
  );
  for (const label of labels) expect(label).not.toMatch(internalId);
  await expect(page.getByTestId("delivery-tab-benchmark")).toHaveText("Benchmark");
}

/** Opens Design × Dynamic, Delivery, and clicks the Benchmark tab next to the board. */
async function openBenchmarkTab(page: Page): Promise<string[]> {
  const errors: string[] = [];
  page.on("console", (m) => m.type() === "error" && errors.push(m.text()));
  await openView(page, "board");
  // Benchmark is a tab of the Delivery view, never one of the View tabs.
  await expect(page.getByTestId("axis-switcher-view")).not.toContainText("Benchmark");
  await page.getByTestId("delivery-tab-benchmark").click();
  await expect(page.getByTestId("delivery-tab-benchmark")).toHaveAttribute("aria-selected", "true");
  await expect(page.locator('[data-testid="view-benchmark"] .view-description')).toBeVisible();
  return errors;
}

test("REQ-407 COM-2118: Delivery Benchmark names the promotion step by its title @benchmark-tab @ids1430", async ({ page }) => {
  await stubNoResults(page);
  await stubBenchmarkTitles(page, [["COM-2117", "Run the promotion benchmark"]]);
  const errors = await openBenchmarkTab(page);
  const view = page.getByTestId("view-benchmark");
  await expect(view).toContainText("Run the promotion benchmark");
  await expect(view.getByTestId("benchmark-row")).toHaveCount(0);
  await expectHumanLabels(page);
  await expect(page.locator(ERROR_TOAST)).toHaveCount(0);
  expect(errors).toEqual([]);
  await step(page, null, "benchmark-tab-empty");
});

for (const [state, titles] of [
  ["missing", []],
  ["blank", [["COM-2117", "   "]]],
  ["id-only", [["COM-2117", "COM-2117"]]],
] as [string, [string, string][]][]) {
  test(`REQ-407: Delivery Benchmark uses a neutral promotion label for ${state} titles @ids1430`, async ({ page }) => {
    await stubNoResults(page);
    await stubBenchmarkTitles(page, titles);
    const errors = await openBenchmarkTab(page);
    await expect(page.getByTestId("view-benchmark")).toContainText("Run benchmark samples");
    await expectHumanLabels(page);
    await expect(page.locator(ERROR_TOAST)).toHaveCount(0);
    expect(errors).toEqual([]);
    await step(page, null, `benchmark-title-${state}`);
  });
}

test("REQ-407 COM-2118: each sample has a human label with cost, time and confirmation next to history @benchmark-scorecard @ids1430", async ({ page }) => {
  journalBenchmarkResults(readPorts().projectDir);
  await stubBenchmarkTitles(page, [
    [NEW_BUILD, "Candidate release"], [OLD_BUILD, "   "],
    ["BM-E2E-1", "Registration sample"], ["BM-E2E-2", "BM-E2E-2"],
  ]);
  const errors = await openBenchmarkTab(page);
  const rows = page.locator('[data-testid="view-benchmark"] [data-testid="benchmark-row"][data-build-id^="e2e-bench-"]');
  await expect(rows).toHaveCount(4);

  const latest = page.locator(`[data-testid="benchmark-row"][data-build-id="${NEW_BUILD}"][data-sample-id="BM-E2E-1"]`);
  await expect(latest.locator('[data-field="build"]')).toHaveText("Candidate release");
  await expect(latest.locator('[data-field="sample"]')).toHaveText("Registration sample");
  await expect(latest.locator('[data-field="cost"]')).toHaveText("0.5800");
  await expect(latest.locator('[data-field="time"]')).toHaveText("70.2 s");
  await expect(latest.locator('[data-field="confirmed"]')).toHaveText("no");
  await expect(latest.locator('[data-field="history-cost"]')).toHaveText("0.4200");
  await expect(latest.locator('[data-field="history-time"]')).toHaveText("61.0 s");
  await expect(latest.locator('[data-field="history-confirmed"]')).toHaveText("100 %");

  const first = page.locator(`[data-testid="benchmark-row"][data-build-id="${OLD_BUILD}"][data-sample-id="BM-E2E-2"]`);
  await expect(first.locator('[data-field="build"]')).toHaveText("Build 2");
  await expect(first.locator('[data-field="sample"]')).toHaveText("Sample 2");
  await expect(first.locator('[data-field="confirmed"]')).toHaveText("yes");
  await expect(first.locator('[data-field="history-cost"]')).toHaveText("—");

  await expectHumanLabels(page);
  await expect(page.locator(ERROR_TOAST)).toHaveCount(0);
  expect(errors).toEqual([]);
  await step(page, null, "benchmark-scorecard");
});
