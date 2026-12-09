import { expect, type Page } from "@playwright/test";
import { test } from "./console-guard.js";
import { OSS_ELEMENT_VIEW_AXES, openElementViewByUrl, openView, readPorts, step } from "./helpers.js";

/**
 * COM-007 on the design × text dashboard (SCR-008): validation run, issue
 * list and metric cards render there, never in a bottom panel. These specs
 * are written before the ValidationPanel leftovers are removed.
 *
 * @implements COM-007
 * @implements STE-017
 * @implements SCR-008
 * @implements SCR-006
 */

const DASHBOARD = '[data-testid="validation-metrics-dashboard"]';

/** Counts the MCP `tools/call` POSTs for `tool` the page issues. */
function countToolCalls(page: Page, tool: string): () => number {
  let n = 0;
  page.on("request", (r) => {
    if (r.method() !== "POST" || !/mcp/i.test(r.url())) return;
    const body = r.postData() ?? "";
    if (body.includes('"tools/call"') && body.includes(`"${tool}"`)) n++;
  });
  return () => n;
}

test("run_metrics only while the dashboard is shown @dashboard-metrics-lazy", async ({ page }) => {
  const metricsCalls = countToolCalls(page, "run_metrics");
  await openView(page, "trace");
  await page.waitForTimeout(2_000);
  expect(metricsCalls()).toBe(0);

  await openView(page, "diagram");
  await expect(page.locator(DASHBOARD)).toBeVisible();
  await expect(page.locator('[data-testid="metric-card-coverage"]')).toBeVisible();
  await page.waitForTimeout(2_000);
  expect(metricsCalls()).toBe(1);
});

test("run_validation calls run_validate only on the run button @dashboard-run-validation", async ({ page }) => {
  const validateCalls = countToolCalls(page, "run_validate");
  await openView(page, "diagram");
  const dashboard = page.locator(DASHBOARD);
  await expect(dashboard).toBeVisible();
  await expect(dashboard).toContainText("Validation has not been run yet");
  expect(validateCalls()).toBe(0);

  await dashboard.locator('button[data-spec-id="WID-058"]').click();
  await expect(dashboard).not.toContainText("Validation has not been run yet");
  await expect(dashboard).toContainText(/All checks passed|issues? found/);
  expect(validateCalls()).toBe(1);
});

function toolResult(id: unknown, text: string, isError = false) {
  return { jsonrpc: "2.0", id, result: { isError, content: [{ type: "text", text }] } };
}

/**
 * WID-058: no run_validate on opening the dashboard, on changing the filter
 * or the selected element; exactly one per press of the run button.
 *
 * @implements WID-058
 */
test("design x text dashboard issues run_validate only per button press @wid-058-explicit-run", async ({ page }) => {
  const validateCalls = countToolCalls(page, "run_validate");
  await openView(page, "diagram");
  const dashboard = page.locator(DASHBOARD);
  await expect(dashboard).toBeVisible();
  await dashboard.getByRole("button", { name: /^Issues \(/ }).click();
  await dashboard.getByRole("button", { name: /^Metrics/ }).click().catch(() => {});
  await page.waitForTimeout(1_500);
  expect(validateCalls()).toBe(0);

  await dashboard.locator('button[data-spec-id="WID-058"]').click();
  await expect(dashboard).not.toContainText("Validation has not been run yet");
  expect(validateCalls()).toBe(1);
});

/**
 * WID-058: while a delayed run is in flight the button is disabled and busy
 * and a second press sends no second run_validate call.
 *
 * @implements WID-058
 */
test("run button is disabled and busy during a run, no second call @wid-058-single-flight", async ({ page }) => {
  let release!: () => void;
  const gate = new Promise<void>((resolve) => { release = resolve; });
  let calls = 0;
  await page.route("**/mcp", async (route) => {
    const body = route.request().postDataJSON();
    if (body?.params?.name !== "run_validate") return route.continue();
    calls++;
    await gate;
    await route.fulfill({ json: toolResult(body.id, JSON.stringify({ passed: true, errors: [], warnings: [] })) }).catch(() => {});
  });
  await openView(page, "diagram");
  const dashboard = page.locator(DASHBOARD);
  const button = dashboard.locator('button[data-spec-id="WID-058"]');
  await button.click();
  await expect(button).toBeDisabled();
  await expect(button).toHaveAttribute("aria-busy", "true");
  await button.click({ force: true }).catch(() => {});
  await page.keyboard.press("Enter");
  expect(calls).toBe(1);
  release();
  await expect(button).toBeEnabled();
  await expect(dashboard).toContainText("All checks passed");
  expect(calls).toBe(1);
});

/**
 * WID-058: a failed run shows its pinned error; the release action sends one
 * run_validate with acknowledge_failed true and a new run starts.
 *
 * @implements WID-058
 */
test("failed run is pinned and released by one acknowledge_failed call @validation-failed-release", async ({ page }) => {
  const calls: Array<Record<string, unknown>> = [];
  await page.route("**/mcp", async (route) => {
    const body = route.request().postDataJSON();
    if (body?.params?.name !== "run_validate") return route.continue();
    const args = body.params.arguments as Record<string, unknown>;
    calls.push(args);
    if (calls.length === 1) {
      await route.fulfill({ json: toolResult(body.id, "Validation abc123 failed: refine step crashed", true) });
    } else {
      await route.fulfill({ json: toolResult(body.id, JSON.stringify({ passed: true, errors: [], warnings: [] })) });
    }
  });
  await openView(page, "diagram");
  const dashboard = page.locator(DASHBOARD);
  await dashboard.locator('button[data-spec-id="WID-058"]').click();
  await expect(dashboard.getByRole("alert")).toContainText("failed: refine step crashed");
  const release = dashboard.getByTestId("validation-release");
  await expect(release).toBeVisible();
  expect(calls).toHaveLength(1);
  await release.click();
  await expect(dashboard).toContainText("All checks passed");
  expect(calls).toHaveLength(2);
  expect(calls[1].acknowledge_failed).toBe(true);
  expect(calls[1].request_id).not.toBe(calls[0].request_id);
});

/**
 * SRC-BUG-547: Validate is activated from the keyboard while the real
 * run_validate response is held for 65 s and /capabilities stays healthy.
 * The wait ends at the 10 s limit with an alert that never calls the server
 * unavailable, the previous issues and metric cards stay as they were, and
 * the keyboard retry (also after a reload) sends the same request_id, so the
 * backend reports its one persisted execution instead of applying fixes and
 * refines again.
 *
 * @implements CON-020
 * @implements SRC-BUG-547
 */
test("stalled validation has bounded keyboard recovery and preserves data @dashboard-validation-stalled", async ({ page }) => {
  test.setTimeout(100_000);
  let releaseResponse!: () => void;
  const responseGate = new Promise<void>((resolve) => { releaseResponse = resolve; });
  const identities: string[] = [];
  let heldBackendFinished = false;
  const metricsCalls = countToolCalls(page, "run_metrics");
  await page.route("**/mcp", async (route) => {
    const body = route.request().postDataJSON();
    if (body?.params?.name !== "run_validate") return route.continue();
    identities.push(body.params.arguments.request_id);
    if (identities.length === 1) {
      await route.fulfill({ json: {
        jsonrpc: "2.0", id: body.id,
        result: { content: [{ type: "text", text: JSON.stringify({
          passed: false, errors: [{ element_id: "MOD-1", message: "Previous validation issue" }], warnings: [],
        }) }] },
      } });
      return;
    }
    if (identities.length === 2) {
      // Execute the real backend request, then lose its response. A later
      // retry must retrieve its persisted report rather than execute again.
      const response = await route.fetch();
      heldBackendFinished = true;
      await responseGate;
      await route.fulfill({ response }).catch(() => {}); // the caller may have aborted
      return;
    }
    await route.continue();
  });

  await openView(page, "diagram");
  const dashboard = page.locator(DASHBOARD);
  const button = dashboard.locator('button[data-spec-id="WID-058"]');
  // The dashboard opens on the Metrics tab; issue rows render on Issues.
  const issuesTab = dashboard.getByRole("button", { name: /^Issues \(/ });
  await expect(button).toBeVisible();
  expect(identities).toHaveLength(0);
  await button.focus();
  await page.keyboard.press("Enter");
  await expect(dashboard).toContainText("1 issue found");
  const metricValue = await dashboard.locator('[data-testid="metric-card-coverage"]').textContent();
  const metricsBefore = metricsCalls();

  await button.focus();
  await page.keyboard.press("Space");
  await expect(button).toBeDisabled();
  await expect.poll(() => heldBackendFinished).toBe(true);
  // Keep this a wall-clock browser observation. The faster component suite
  // separately checks the exact 10-second transition with a virtual clock.
  await page.waitForTimeout(65_000);
  await expect(button).toBeEnabled();
  await expect(button).toHaveText("Retry validation");
  await expect(dashboard.getByRole("alert")).toContainText("same validation");
  await expect(dashboard.getByRole("alert")).not.toContainText(/unavailable|server is down/i);
  await expect(dashboard).toContainText("1 issue found");
  expect(identities).toHaveLength(2);
  expect(await dashboard.locator('[data-testid="metric-card-coverage"]').textContent()).toBe(metricValue);
  expect(metricsCalls()).toBe(metricsBefore);
  await issuesTab.click();
  await expect(dashboard).toContainText("Previous validation issue");
  const health = await page.request.get(`http://127.0.0.1:${readPorts().mcpPort}/capabilities`);
  expect(health.ok()).toBe(true);
  await step(page, null, "validation-bounded-recovery", { description: "CON-020 bounded wait, previous data retained" });

  // A reload must retain the interrupted identity and data without auto-run.
  await page.reload();
  await expect(button).toBeVisible();
  await expect(button).toHaveText("Retry validation");
  await issuesTab.click();
  await expect(dashboard).toContainText("Previous validation issue");
  expect(identities).toHaveLength(2);
  await button.focus();
  await page.keyboard.press("Enter");
  await expect(button).toBeEnabled();
  await expect(button).not.toHaveText("Retry validation");
  expect(identities).toHaveLength(3);
  expect(identities[2]).toBe(identities[1]);
  expect(identities[0]).not.toBe(identities[1]);
  releaseResponse();
  await expect(dashboard).not.toContainText("Previous validation issue");
});

/**
 * SRC-BUG-547: "Stop waiting" (keyboard) ends only the browser's wait; the
 * retry joins the same execution and a late response is not applied.
 *
 * @implements CON-020
 * @implements SRC-BUG-547
 */
test("validation Stop waiting cancels only the wait and keyboard retry keeps its identity @dashboard-validation-cancel", async ({ page }) => {
  const identities: string[] = [];
  let releaseResponse!: () => void;
  const gate = new Promise<void>((resolve) => { releaseResponse = resolve; });
  await page.route("**/mcp", async (route) => {
    const body = route.request().postDataJSON();
    if (body?.params?.name !== "run_validate") return route.continue();
    identities.push(body.params.arguments.request_id);
    if (identities.length === 1) {
      await gate;
      await route.fulfill({ json: { jsonrpc: "2.0", id: body.id, result: {
        content: [{ type: "text", text: JSON.stringify({ passed: false, errors: [{message: "Late obsolete response"}], warnings: [] }) }],
      } } }).catch(() => {});
    } else await route.continue();
  });
  await openView(page, "diagram");
  const dashboard = page.locator(DASHBOARD);
  const button = dashboard.locator('button[data-spec-id="WID-058"]');
  await button.focus();
  await page.keyboard.press("Enter");
  await expect.poll(() => identities.length).toBe(1);
  const stop = dashboard.getByRole("button", { name: "Stop waiting", exact: true });
  await stop.focus();
  await page.keyboard.press("Space");
  await expect(button).toBeEnabled();
  await expect(dashboard.getByRole("alert")).toContainText("Stopped waiting");
  await button.focus();
  await page.keyboard.press("Enter");
  await expect(button).toBeEnabled();
  expect(identities).toHaveLength(2);
  expect(identities[1]).toBe(identities[0]);
  releaseResponse();
  await expect(dashboard).not.toContainText("Late obsolete response");
});

/**
 * WID-058: opening the dashboard issues no run_validate call, each click of
 * the run button issues exactly one, and an issue row opens its element.
 *
 * @implements WID-058
 * @implements WID-059
 */
test("dashboard runs validation and issue opens element @dashboard-validation-run", async ({ page }) => {
  const validateCalls = countToolCalls(page, "run_validate");
  await openView(page, "diagram");
  const dashboard = page.locator(DASHBOARD);
  await expect(dashboard).toBeVisible();
  await expect(dashboard).toContainText("Validation has not been run yet");
  await page.waitForTimeout(1_000);
  expect(validateCalls()).toBe(0);
  await step(page, null, "dashboard-before-validation", { description: "WID-058 not run" });

  await dashboard.locator('button[data-spec-id="WID-058"]').click();
  await expect(dashboard).toContainText(/All checks passed|issues? found/);
  expect(validateCalls()).toBe(1);

  const link = dashboard.locator('[data-testid="validation-issue"] button[data-spec-id="WID-059"]').first();
  if ((await link.count()) > 0) {
    await link.click();
    await expect(page.locator('[data-spec-id="SCR-007"]').first()).toBeVisible();
  }
  expect(validateCalls()).toBe(1);
});

test("render_issues lists severity, element id and message @dashboard-render-issues", async ({ page }) => {
  await openView(page, "diagram");
  const dashboard = page.locator(DASHBOARD);
  await dashboard.locator('button[data-spec-id="WID-058"]').click();
  await expect(dashboard).toContainText(/All checks passed|issues? found/);
  const rows = dashboard.locator('[data-testid="validation-issue"]');
  if ((await rows.count()) === 0) return; // a clean model has no rows to inspect
  await expect(rows.first()).toContainText(/ERROR|WARNING/);
  await expect(rows.first().locator("button").first()).toBeVisible();
});

/** @implements CON-058 */
test("render_metrics shows the cards from one run_metrics result @dashboard-render-metrics", async ({ page }) => {
  const metricsCalls = countToolCalls(page, "run_metrics");
  await openView(page, "diagram");
  const dashboard = page.locator(DASHBOARD);
  for (const label of ["Total Elements", "Aspects", "Coverage", "Orphan", "Inner links / element", "Outer links / element"]) {
    await expect(dashboard).toContainText(label);
  }
  for (const id of [
    "metric-card-coverage",
    "metric-card-orphans",
    "metric-card-cross-aspect",
    "metric-card-aspect-breakdown",
    "metric-card-inner-links",
    "metric-card-outer-links",
  ]) {
    await expect(dashboard.locator(`[data-testid="${id}"]`)).toBeVisible();
  }
  // CON-058: both link-density cards show a non-negative figure with one decimal.
  for (const id of ["metric-card-inner-links", "metric-card-outer-links"]) {
    await expect(dashboard.locator(`[data-testid="${id}"]`)).toContainText(/\d+\.\d(?!\d)/);
  }
  expect(metricsCalls()).toBe(1);
});

/**
 * SCR-006: no time × media cell of the main page renders the bottom
 * Validation & Metrics panel — the panel (SCR-008) may only appear inside
 * the design × text dashboard. Each cell's screenshot is the artifact.
 *
 * @implements SCR-006
 */
test("no bottom validation panel on any axis cell @no-bottom-panel", async ({ page }) => {
  for (const { time, media } of OSS_ELEMENT_VIEW_AXES) {
    await openElementViewByUrl(page, { elementId: "MOD-1", time, media });
    await expect(page.locator('[data-spec-id="SCR-006"]').first()).toBeVisible();
    await page.waitForTimeout(1_000);
    const outsideDashboard = await page.evaluate(() =>
      Array.from(document.querySelectorAll('[data-spec-id="SCR-008"], [data-testid="bottom-panel"]')).filter(
        (el) => !el.closest('[data-testid="aspect-dashboard"], [data-testid="model-dashboard"]'),
      ).length,
    );
    expect(outsideDashboard, `bottom panel rendered on ${time} × ${media}`).toBe(0);
    await step(page, null, `no-bottom-panel-${time}-${media}`, { description: `SCR-006 ${time} × ${media}` });
  }
});

const METRIC_CARDS: { testId: string; title: RegExp }[] = [
  { testId: "metric-card-coverage", title: /Coverage/ },
  { testId: "metric-card-orphans", title: /Orphans/ },
  { testId: "metric-card-cross-aspect", title: /Cross-aspect/i },
  { testId: "metric-card-aspect-breakdown", title: /Aspect/ },
];

/** The dashboard state a return from a report must keep: the aspect filter
 * (the active tree aspect and the dashboard's aspect rows). The diagram type
 * has no rendering of its own on design × text, so the dashboard rows are
 * its only observable effect too. */
async function dashboardState(page: Page): Promise<string> {
  const active = page.locator(".aspect-header.active");
  const aspect = (await active.count()) > 0 ? ((await active.first().textContent()) ?? "") : "";
  const rows = await page.locator('[data-testid="aspect-dashboard-row"] td:first-child').allTextContents();
  return JSON.stringify({ aspect: aspect.trim(), rows });
}

/**
 * WID-032: every metric card on the design × text dashboard is an
 * activatable button — role, tab stop, accessible name with title and value,
 * a focus-visible outline, activation by click, Enter and Space (no page
 * scroll) — and CON-014's Back affordance and history back both return to
 * the dashboard with its aspect filter kept and focus on the activated card.
 *
 * @implements WID-032
 * @implements CON-013
 * @implements CON-014
 */
test("metric cards on the dashboard are activatable buttons @dashboard-metric-card", async ({ page }) => {
  // Model-wide dashboard: Orphans and Cross-aspect are shown only without an aspect scope.
  await openView(page, "diagram");
  await expect(page.locator('[data-testid="model-dashboard"]')).toBeVisible();
  const dashboard = page.locator(DASHBOARD);
  const before = await dashboardState(page);

  const activate = async (testId: string, how: "click" | "Enter" | " ") => {
    const card = dashboard.locator(`[data-testid="${testId}"]`);
    if (how === "click") {
      await card.click();
    } else {
      await card.focus();
      const scrollBefore = await page.evaluate(() => window.scrollY);
      await page.keyboard.press(how === " " ? "Space" : "Enter");
      expect(await page.evaluate(() => window.scrollY), "Space/Enter must not scroll the page").toBe(scrollBefore);
    }
    await expect(page.locator('[data-testid="detail-report-title"]')).toBeVisible();
  };

  for (const { testId, title } of METRIC_CARDS) {
    const card = dashboard.locator(`[data-testid="${testId}"]`);
    await expect(card).toBeVisible();
    await expect(card).toHaveAttribute("role", "button");
    await expect(card).toHaveAttribute("tabindex", "0");
    const name = (await card.getAttribute("aria-label")) ?? "";
    expect(name).toMatch(title);
    expect(name, `${testId} accessible name carries the value`).toMatch(/\d/);

    // Keyboard focus shows a visible focus-visible outline.
    await card.focus();
    await page.keyboard.press("Shift+Tab");
    await page.keyboard.press("Tab");
    await expect(card).toBeFocused();
    const outline = await card.evaluate((el) => getComputedStyle(el).outlineStyle);
    expect(outline).not.toBe("none");
    expect(await card.evaluate((el) => getComputedStyle(el).cursor)).toBe("pointer");

    for (const how of ["click", "Enter", " "] as const) {
      await activate(testId, how);
      await page.locator('[data-testid="detail-report-back"]').click();
      await expect(dashboard.locator(`[data-testid="${testId}"]`)).toBeVisible();
    }
  }

  // Screenshot of the dashboard with one card keyboard-focused.
  const coverage = dashboard.locator('[data-testid="metric-card-coverage"]');
  await coverage.focus();
  await page.keyboard.press("Shift+Tab");
  await page.keyboard.press("Tab");
  await expect(coverage).toBeFocused();
  await step(page, null, "dashboard-metric-card-focused", { description: "WID-032 focused metric card" });

  // Back affordance with the keyboard (Enter).
  await activate("metric-card-coverage", "Enter");
  await expect(page.locator('[data-testid="detail-report-title"]')).toContainText("Traceability Matrix");
  await page.locator('[data-testid="detail-report-back"]').focus();
  await page.keyboard.press("Enter");
  await expect(page.locator('[data-testid="model-dashboard"]')).toBeVisible();
  await expect(dashboard.locator('[data-testid="metric-card-coverage"]')).toBeFocused();
  expect(await dashboardState(page)).toBe(before);

  // History back gesture.
  await activate("metric-card-orphans", "Enter");
  await page.goBack();
  await expect(page.locator('[data-testid="model-dashboard"]')).toBeVisible();
  await expect(dashboard.locator('[data-testid="metric-card-orphans"]')).toBeFocused();
  expect(await dashboardState(page)).toBe(before);
});

/**
 * WID-060: the coverage heat map on the design × text dashboard — one row per
 * aspect with the percentage printed in each cell, a tooltip with
 * covered/total and unlinked count, and a cell click opening the tree
 * filtered to that aspect's uncovered elements — all from the one
 * `run_metrics` result the cards use.
 *
 * @implements WID-060
 */
test("coverage heat map on the dashboard @dashboard-heat-map", async ({ page }) => {
  const metricsCalls = countToolCalls(page, "run_metrics");
  await openView(page, "diagram");
  const heatMap = page.locator(`${DASHBOARD} [data-spec-id="WID-060"]`);
  await expect(heatMap).toBeVisible();
  const cells = heatMap.locator('[data-testid^="coverage-cell-"]');
  expect(await cells.count()).toBeGreaterThan(0);
  for (const text of await cells.allTextContents()) {
    expect(text.trim()).toMatch(/^(\d{1,3}%|—)$/);
  }
  await step(page, null, "dashboard-heat-map", { description: "WID-060 coverage heat map" });

  const cell = heatMap.locator('[data-testid^="coverage-cell-"][role="button"]').first();
  await expect(cell).toBeVisible();
  await cell.hover();
  expect(await cell.getAttribute("data-tip")).toMatch(/\d+\/\d+ covered, \d+ without links/);

  await cell.click();
  await expect.poll(() => new URL(page.url()).searchParams.get("unlinked")).toBe("1");
  await expect.poll(() => new URL(page.url()).searchParams.get("onlyAspect")).not.toBeNull();
  await page.waitForTimeout(1_000);
  expect(metricsCalls()).toBe(1);
});

/**
 * WID-137: the dashboard shows the stored result of the last automatic
 * validation (time, error and warning counts, open findings that open their
 * element); a failed run shows the failure instead. No run_validate call.
 *
 * @implements WID-137
 * @implements REQ-435
 */
test("dashboard shows the last automatic validation @dashboard-auto-validation", async ({ page }) => {
  const validateCalls = countToolCalls(page, "run_validate");
  let record: Record<string, unknown> = {
    run_at: "2026-11-01T10:00:00Z",
    errors: [{ message: "MOD-1 has no implementing code" }],
    warnings: [{ message: "COM-007 has no description" }],
    breached: [],
  };
  await page.route("**/mcp", async (route) => {
    const body = route.request().postDataJSON();
    if (body?.params?.name !== "journal_query" || !body.params.arguments?.kinds?.includes("validation/continuous")) {
      return route.continue();
    }
    await route.fulfill({ json: toolResult(body.id, JSON.stringify({ events: [{ kind: "validation/continuous", payload: record }] })) });
  });

  await openView(page, "diagram");
  const panel = page.getByTestId("auto-validation-panel");
  await expect(panel).toBeVisible();
  await expect(panel.getByTestId("auto-validation-summary")).toContainText("2026-11-01T10:00:00Z");
  await expect(panel.getByTestId("auto-validation-summary")).toContainText("errors: 1, warnings: 1");
  const finding = panel.getByTestId("auto-validation-finding").first();
  await expect(finding).toContainText("MOD-1 has no implementing code");
  // WID-137: compare the validation component at its reference width; CON-071
  // lets registered axis labels change the surrounding dashboard's width.
  await panel.evaluate((element) => { element.style.width = "1009px"; });
  await expect(panel).toHaveScreenshot("dashboard-auto-validation.png", { maxDiffPixelRatio: 0.05 });

  await finding.getByTestId("element-link").click();
  await expect(page.getByTestId("element-design-text").first().getByTestId("design-header-id")).toHaveText("MOD-1");

  record = { run_at: "2026-11-01T11:00:00Z", failed: "validation could not start" };
  await page.reload();
  await openView(page, "diagram");
  await expect(page.getByTestId("auto-validation-failed")).toContainText("validation could not start");
  await expect(page.getByTestId("auto-validation-summary")).toHaveCount(0);
  expect(validateCalls()).toBe(0);
});

/**
 * WID-137: neutral state without an automatic run; a seeded record shows
 * time, counts and findings (a finding opens its element); a newer failed
 * record shows the failure. Only the newest record counts, its errors and
 * warnings are the open findings, older findings are not listed. No
 * run_validate call, no console error, no error toast.
 *
 * @implements WID-137
 */
test("dashboard lists open findings of the newest automatic record only @dashboard-auto-validation-states", async ({ page }) => {
  const validateCalls = countToolCalls(page, "run_validate");
  const consoleErrors: string[] = [];
  page.on("console", (msg) => { if (msg.type() === "error") consoleErrors.push(msg.text()); });
  const older = { run_at: "2026-11-01T09:00:00Z", errors: [{ message: "MOD-1 has no implementing code" }], warnings: [] };
  const seeded = { run_at: "2026-11-01T12:00:00Z", errors: [{ message: "MOD-1 has no description" }], warnings: [{ message: "COM-007 has no description" }] };
  const failed = { run_at: "2026-11-01T13:00:00Z", failed: "validation could not start" };
  let records: Record<string, unknown>[] = []; // newest first
  await page.route("**/mcp", async (route) => {
    const body = route.request().postDataJSON();
    if (body?.params?.name !== "journal_query" || !body.params.arguments?.kinds?.includes("validation/continuous")) {
      return route.continue();
    }
    const events = records.map((payload) => ({ kind: "validation/continuous", payload }));
    await route.fulfill({ json: toolResult(body.id, JSON.stringify({ events: events.slice(0, body.params.arguments.limit ?? 1) })) });
  });
  const panelOf = async () => {
    await openView(page, "diagram");
    const panel = page.getByTestId("auto-validation-panel");
    await expect(panel).toBeVisible();
    return panel;
  };

  // Neutral state: no automatic run yet.
  let panel = await panelOf();
  await expect(panel).toContainText("No automatic validation has run yet");
  await expect(panel.getByTestId("auto-validation-summary")).toHaveCount(0);
  await expect(panel.getByTestId("auto-validation-finding")).toHaveCount(0);
  await step(page, null, "dashboard-auto-validation-neutral", { description: "WID-137 no automatic run" });

  // Seeded record: the newest wins over the older one.
  records = [seeded, older];
  await page.reload();
  panel = await panelOf();
  const summary = panel.getByTestId("auto-validation-summary");
  await expect(summary).toContainText("2026-11-01T12:00:00Z");
  await expect(summary).toContainText("errors: 1, warnings: 1");
  await expect(panel.getByTestId("auto-validation-finding")).toHaveCount(2);
  await expect(panel).toContainText("COM-007 has no description");
  await expect(panel).not.toContainText("MOD-1 has no implementing code");
  await step(page, null, "dashboard-auto-validation-record", { description: "WID-137 newest record, counts and findings" });
  await panel.getByTestId("auto-validation-finding").first().getByTestId("element-link").click();
  await expect(page.getByTestId("element-design-text").first().getByTestId("design-header-id")).toHaveText("MOD-1");

  // Newer failed record: the failure is shown instead of counts.
  records = [failed, seeded, older];
  await page.reload();
  panel = await panelOf();
  await expect(panel.getByTestId("auto-validation-failed")).toContainText("validation could not start");
  await expect(panel.getByTestId("auto-validation-failed")).toContainText("2026-11-01T13:00:00Z");
  await expect(panel.getByTestId("auto-validation-summary")).toHaveCount(0);
  await step(page, null, "dashboard-auto-validation-failed", { description: "WID-137 newest record failed" });

  expect(validateCalls()).toBe(0);
  expect(consoleErrors).toEqual([]);
  await expect(page.locator('[data-testid*="toast"][role="alert"], [data-testid="error-toast"]')).toHaveCount(0);
});
