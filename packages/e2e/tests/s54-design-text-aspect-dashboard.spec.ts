import fs from "node:fs";
import path from "node:path";
import { expect, type Locator, type Page } from "@playwright/test";
import { test } from "./console-guard.js";
import { openView, readPorts, step, uiLabel, mcpCallTool } from "./helpers.js";

/**
 * S54 — the design × text dashboards (WID-079's controls): one aspect's
 * dashboard (CON-032), the whole-model dashboard with one row per aspect
 * (CON-033), and the validation drill-down (CON-034). No Mermaid diagram,
 * and the dashboard never starts run_validate itself (WID-058).
 *
 * @implements CON-032
 * @implements CON-033
 * @implements CON-033.render_spec_summary_table
 * @implements CON-034
 * @implements CON-053
 */

/** REQ-073: MCP calls in the first 10 s of the page. */
const PAGE_CALL_BUDGET = 30;
/** REQ-048: the call budget of run_metrics and delivery_status. */
const CALL_BUDGET_MS = 200;
const BUDGETED_TOOLS = ["run_metrics", "delivery_status"];

interface McpCall {
  tool: string;
  startedMs: number;
  durationMs: number | null;
  serverMs?: number;
}

function toolOf(body: string): string {
  try {
    const msg = JSON.parse(body) as { method?: string; params?: { name?: string } };
    return msg.params?.name ?? msg.method ?? "?";
  } catch {
    return "?";
  }
}

/** Records every MCP POST the page sends, with its tool and duration. */
function recordMcpCalls(page: Page): McpCall[] {
  const t0 = Date.now();
  const calls: McpCall[] = [];
  const byRequest = new Map<object, McpCall>();
  page.on("request", (r) => {
    if (r.method() !== "POST" || !/mcp/i.test(r.url())) return;
    const call = { tool: toolOf(r.postData() || ""), startedMs: Date.now() - t0, durationMs: null };
    calls.push(call);
    byRequest.set(r, call);
  });
  page.on("requestfinished", (r) => {
    const call = byRequest.get(r);
    if (call) {
      const t = r.timing();
      call.durationMs = Math.round(t.responseEnd);
      call.serverMs = Math.round(t.responseStart - t.requestStart);
    }
  });
  return calls;
}

async function saveNetworkLog(calls: McpCall[]): Promise<void> {
  const info = test.info();
  const file = path.join(info.outputDir, "network-log.json");
  await fs.promises.mkdir(info.outputDir, { recursive: true });
  await fs.promises.writeFile(file, JSON.stringify(calls, null, 2));
  await info.attach("network-log", { path: file, contentType: "application/json" });
}

/** CON-032: the dashboard's headers, in order, named by the presentation catalogue. */
async function expectColumns(dash: Locator): Promise<void> {
  const keys = ["dashColAspect", "dashColRequirements", "dashColByStatus", "dashColReviewed", "dashColVerifiedDesign", "dashColVerifiedRun", "dashColErrors", "dashColWarnings"];
  const heads = (await dash.locator("thead th").allTextContents()).map((t) => t.replace(/ⓘ/g, "").trim());
  expect(heads).toHaveLength(keys.length);
  keys.forEach((k, i) => expect(heads[i].startsWith(uiLabel(k)), `column ${i}: ${heads[i]}`).toBe(true));
  expect(heads.some((h) => /^(Total|Completeness|Coverage)/.test(h))).toBe(false);
}

test("S54 design × text aspect dashboard @design-text-aspect-dashboard", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(e.message));

  // Warm-up load (REQ-048 budgets a warmed stand): select the aspect once;
  // the page keeps it across the reload measured below. The run_metrics figures
  // must arrive first: a reload while the cold call is in flight measures a
  // second cold compute (SRC-BUG-1066, SCR-006#AC-11).
  await openView(page, "diagram");
  await page.locator('[data-spec-id="WID-014"] [data-testid="tree-aspect-sources"]').click();
  const dash = page.locator('[data-spec-id="CON-032"]');
  await expect(dash).toBeVisible();
  await expect(dash.locator('[data-testid="aspect-dashboard-row"] [data-testid="aspect-reviewed"]').first()).toHaveText(/^(\d+%|—)$/);

  const calls = recordMcpCalls(page);
  await page.reload();
  await expect(dash).toBeVisible();
  const rows = dash.locator('[data-testid="aspect-dashboard-row"]');
  await expect(rows).toHaveCount(1);
  await expect(rows.first().locator('[data-testid="aspect-total"]')).toHaveText(/^\d+$/);
  await expect(rows.first().locator('[data-testid="aspect-statuses"]')).toHaveText(/\w+: \d+/);
  await expectColumns(dash);
  // CON-060: a percentage, or — when the aspect has no value.
  for (const id of ["aspect-reviewed", "aspect-verified-design"]) {
    await expect(rows.first().locator(`[data-testid="${id}"]`)).toHaveText(/^(\d+%|—)$/);
  }
  await expect(rows.first().locator('[data-testid="aspect-verified-run"]')).not.toHaveText("");
  await expect(page.locator(".mermaid, [data-testid='mermaid-diagram'], [data-spec-id='WID-010'] svg")).toHaveCount(0);

  // REQ-073: the page budget over the first 10 s; REQ-048: the call budget
  // of run_metrics and delivery_status only.
  await page.waitForTimeout(10_000);
  await saveNetworkLog(calls);
  expect(calls.filter((c) => c.tool === "run_validate")).toHaveLength(0);
  expect(calls.length).toBeLessThanOrEqual(PAGE_CALL_BUDGET);
  for (const c of calls.filter((c) => BUDGETED_TOOLS.includes(c.tool))) {
    expect(c.durationMs, `${c.tool} took ${c.durationMs} ms`).not.toBeNull();
    expect(c.durationMs!).toBeLessThanOrEqual(CALL_BUDGET_MS);
  }

  // Validation counts by severity, from the panel's own button (WID-058).
  await page.locator('button[data-spec-id="WID-058"]').click();
  await expect(rows.first().locator('[data-testid="validation-count-error"]')).toHaveText(/^\d+$/);
  await expect(rows.first().locator('[data-testid="validation-count-warning"]')).toHaveText(/^\d+$/);
  await step(page, null, "design-text-aspect-dashboard", { description: "design × text aspect dashboard" });
  await expect(dash).toHaveScreenshot("design-text-aspect-dashboard.png", { maxDiffPixelRatio: 0.05 });
  expect(errors).toEqual([]);
});

test("S54 design × text whole-model dashboard @design-text-model-dashboard", async ({ page }) => {
  await openView(page, "diagram");
  const dash = page.locator('[data-spec-id="CON-033"]');
  await expect(dash).toBeVisible();
  const rows = dash.locator('[data-testid="aspect-dashboard-row"]');
  await expect(rows.first()).toBeVisible();
  expect(await rows.count()).toBeGreaterThan(1);
  const names = await rows.locator("td:first-child").allTextContents();
  expect(new Set(names).size).toBe(names.length);
  for (const row of await rows.all()) {
    await expect(row.locator('[data-testid="aspect-total"]')).toHaveText(/^\d+$/);
    await expect(row.locator('[data-testid="aspect-statuses"]')).toHaveText(/\w+: \d+/);
  }
  await expect(page.locator(".mermaid, [data-testid='mermaid-diagram']")).toHaveCount(0);
  await step(page, null, "design-text-model-dashboard", { description: "one row per aspect" });
});

/** @implements CON-033 @implements CON-033.render_spec_summary_table */
test("S54 design × text whole-model Spec summary table header and aspect column nowrap @design-text-spec-nowrap", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(`pageerror: ${e.message}`));
  page.on("console", (msg) => {
    if (msg.type() === "error") errors.push(`console.error: ${msg.text()}`);
  });
  await page.route("**/api/funnel/ui-view", (route) => route.fulfill({ status: 204 }));

  await openView(page, "diagram");
  const dash = page.locator('[data-spec-id="CON-033"]');
  await expect(dash).toBeVisible();
  const table = dash.locator("table.report-table").first();
  await expect(table).toBeVisible();

  const rows = table.locator('tbody tr[data-testid="aspect-dashboard-row"]');
  await expect(rows.first()).toBeVisible();
  expect(await rows.count()).toBeGreaterThan(1);
  await expect(dash.locator('[data-testid="aspect-reviewed-skeleton"]')).toHaveCount(0, { timeout: 10_000 });
  await expectColumns(dash);
  await expect(table.locator("table[style], thead[style], tbody[style], tr[style], th[style], td[style]")).toHaveCount(0);
  await page.evaluate(() => document.fonts.ready);

  await step(page, null, "design-text-spec-nowrap", {
    description: "whole-model Spec summary table header and aspect column nowrap",
  });

  const checkNoWrapCells = async (cells: Locator, kind: string) => {
    const count = await cells.count();
    expect(count, `${kind}: non-empty`).toBeGreaterThan(0);
    const metrics = await cells.evaluateAll((els) =>
      els.map((el) => {
        const node = el as HTMLElement;
        const cs = getComputedStyle(node);
        const range = document.createRange();
        range.selectNodeContents(node);
        const rects = [...range.getClientRects()].filter((r) => r.width > 0 && r.height > 0);
        const first = rects[0];
        const wrappedInline = rects.some(
          (r) => first !== undefined && (r.top >= first.bottom - 1 || first.top >= r.bottom - 1),
        );
        const walker = document.createTreeWalker(node, NodeFilter.SHOW_TEXT);
        let maxTextNodeLines = 0;
        for (let t = walker.nextNode(); t; t = walker.nextNode()) {
          if (!(t.textContent ?? "").trim()) continue;
          const tr = document.createRange();
          tr.selectNodeContents(t);
          const lineRects = [...tr.getClientRects()].filter((r) => r.width > 0 && r.height > 0);
          if (lineRects.length > maxTextNodeLines) maxTextNodeLines = lineRects.length;
        }
        return {
          text: (node.textContent ?? "").replace(/\s+/g, " ").trim(),
          whiteSpace: cs.whiteSpace,
          clientWidth: node.clientWidth,
          scrollWidth: node.scrollWidth,
          maxTextNodeLines,
          wrappedInline,
        };
      }),
    );
    for (const m of metrics) {
      expect(m.text.length, `${kind} text present`).toBeGreaterThan(0);
      expect(m.whiteSpace, `${kind} "${m.text}" white-space`).toBe("nowrap");
      expect(m.maxTextNodeLines, `${kind} "${m.text}" single line without trailing-letter wrap`).toBe(1);
      expect(m.wrappedInline, `${kind} "${m.text}" inline children on single line`).toBe(false);
      expect(m.scrollWidth, `${kind} "${m.text}" fits cell width`).toBeLessThanOrEqual(m.clientWidth + 2);
    }
  };

  await checkNoWrapCells(table.locator("thead th"), "header");
  await checkNoWrapCells(rows.locator(":scope > :first-child"), "aspect");

  await expect(
    page.locator('[role="alert"]:not(#__next-route-announcer__), .toast-error, [data-testid="error-toast"], [data-testid*="toast"][data-kind="error"]'),
  ).toHaveCount(0);
  expect(errors, "no console or page errors").toEqual([]);
});

test("S54 dashboard validation count drills down to issues @dashboard-validation-drilldown", async ({ page }) => {
  const calls = recordMcpCalls(page);
  await openView(page, "diagram");
  const dash = page.locator('[data-spec-id="CON-033"]');
  await expect(dash).toBeVisible();
  // WID-058: the dashboard never starts validation; the panel's button does.
  expect(calls.filter((c) => c.tool === "run_validate")).toHaveLength(0);
  await page.locator('button[data-spec-id="WID-058"]').click();
  await expect(page.locator('button[data-spec-id="WID-058"]')).toBeEnabled();

  const count = dash.locator('button[data-testid^="validation-count-"]:not([disabled])').first();
  await expect(count).toBeVisible();
  const expected = Number(await count.textContent());
  await count.click();
  const list = page.locator('[data-spec-id="CON-034"]');
  await expect(list).toBeVisible();
  const issues = list.locator('[data-testid="validation-issue-row"]');
  await expect(issues).toHaveCount(expected);
  await step(page, null, "validation-issue-list", { description: "issues behind the count" });

  const elementId = ((await issues.first().textContent()) ?? "").split(" — ")[0].trim();
  await issues.first().click();
  await expect(
    page.locator(`[data-spec-id="WID-014"] .element-item.selected[data-element-id="${elementId}"]`),
  ).toBeVisible();
  await expect(page.locator('[data-testid="element-design-text"]').first()).toBeVisible();
  expect(new URL(page.url()).searchParams.get("element")).toBe(elementId);
  expect(calls.filter((c) => c.tool === "run_validate")).toHaveLength(1);
  await step(page, null, "issue-selects-element", { description: "issue row selects its element" });
});

/** Answers one MCP tool call (optionally after a delay); everything else goes through. */
async function stubTool(page: Page, tool: string, answer: unknown, delayMs = 0): Promise<void> {
  await page.route("**/mcp", async (route) => {
    let body: { id?: number; params?: { name?: string } } | undefined;
    try {
      body = route.request().postDataJSON();
    } catch {
      body = undefined;
    }
    if (body?.params?.name !== tool) return route.continue();
    if (delayMs) await new Promise((r) => setTimeout(r, delayMs));
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        jsonrpc: "2.0",
        id: body.id,
        result: { content: [{ type: "text", text: JSON.stringify(answer) }] },
      }),
    });
  });
}

const METRICS_BASE = { total_elements: 2, coverage_ratio: 1, orphan_elements: 0, cross_aspect_relationships: 0, aspects: { modules: 2 }, host: "local" };
const rowOf = (over: Record<string, unknown>) => ({
  aspect_id: "modules", aspect_name: "modules", total_elements: 2, covered_elements: 2, uncovered_count: 0,
  coverage_ratio: 1, reviewed_ratio: 1, verified_design_ratio: 0.5, ...over,
});
const metricsOf = (over: Record<string, unknown>) => ({ ...METRICS_BASE, coverage_by_aspect: [rowOf(over)] });

async function openModules(page: Page): Promise<Locator> {
  await openView(page, "diagram");
  await page.locator('[data-spec-id="WID-014"] [data-testid="tree-aspect-modules"]').click();
  const dash = page.locator('[data-spec-id="CON-032"]');
  await expect(dash).toBeVisible();
  return dash;
}

test("S54 counts, completeness apart from coverage, no element_view burst @design-text-aspect-counts", async ({ page }) => {
  const calls = recordMcpCalls(page);
  const dash = await openModules(page);
  const row = dash.locator('[data-testid="aspect-dashboard-row"]');
  await expect(row).toHaveCount(1);
  await expectColumns(dash);

  // @implements REQ-213 — reads use the same fixture-scoped client as writes and cleanup.
  const list = JSON.parse(await mcpCallTool(readPorts().mcpPort, "list_all_elements", {})) as {
    elements: { aspect: string; status?: string }[];
  };
  const mine = list.elements.filter((e) => e.aspect === "modules");
  await expect(row.locator('[data-testid="aspect-total"]')).toHaveText(String(mine.length));
  const byStatus = new Map<string, number>();
  for (const e of mine) byStatus.set(e.status || "none", (byStatus.get(e.status || "none") || 0) + 1);
  for (const [s, n] of byStatus) await expect(row.locator('[data-testid="aspect-statuses"]')).toContainText(`${s}: ${n}`);

  // Verified (design) is its own figure: never the Reviewed / heat-map number
  // when the two differ. The fixture's MOD-1 is confirmed with no criterion.
  const reviewed = row.locator('[data-testid="aspect-reviewed"]');
  const design = row.locator('[data-testid="aspect-verified-design"]');
  await expect(reviewed).toHaveText(/^\d+%$/);
  await expect(design).toHaveText(/^(\d+%|—)$/);
  const coverage = ((await page.locator('[data-testid="coverage-cell-modules"]').textContent()) ?? "").trim();
  expect(((await reviewed.textContent()) ?? "").trim()).toBe(coverage);
  expect(((await design.textContent()) ?? "").trim()).not.toBe(coverage);

  // Everything comes from the one run_metrics read: no per-element burst.
  await page.waitForTimeout(2_000);
  expect(calls.filter((c) => c.tool === "load_card")).toHaveLength(0);
  expect(calls.filter((c) => c.tool === "run_metrics").length).toBeLessThanOrEqual(3);
  await step(page, null, "design-text-aspect-counts", { description: "counts and Verified figures" });
});

test("S54 delayed run_metrics shows a skeleton, not a number @design-text-completeness-skeleton", async ({ page }) => {
  await stubTool(page, "run_metrics", metricsOf({}), 2_000);
  const dash = await openModules(page);
  for (const id of ["aspect-reviewed", "aspect-verified-design", "aspect-verified-run"]) {
    const cell = dash.locator(`[data-testid="${id}"]`);
    await expect(cell.locator(`[data-testid="${id}-skeleton"]`)).toBeVisible();
    await expect(cell).not.toHaveText(/\d+%/);
  }
  await expect(dash.locator('[data-testid="aspect-reviewed-skeleton"]')).toHaveCount(0, { timeout: 10_000 });
});

test("S54 Verified (run): partial invalidation after a deploy @design-text-verified-run", async ({ page }) => {
  // Before the deploy: both elements verified on the host.
  await stubTool(page, "run_metrics", metricsOf({ verified_run_ratio: 1, verified_run_unverified_since: null }));
  let dash = await openModules(page);
  const cell = () => dash.locator('[data-testid="aspect-verified-run"]');
  await expect(cell()).toHaveText("100%");
  await step(page, null, "verified-run-before-deploy", { description: "Verified (run) before the deploy" });

  // After a deploy record with a new revision: only the changed element drops out.
  await page.unrouteAll({ behavior: "ignoreErrors" });
  await stubTool(
    page,
    "run_metrics",
    metricsOf({ verified_run_ratio: 0.5, verified_run_unverified_since: { revision: 7, element_ids: ["MOD-2"] } }),
  );
  dash = await openModules(page);
  const btn = cell().locator('[data-testid="verified-run-unverified"]');
  await expect(btn).toHaveText("50 % · 1 unverified since 7");
  await btn.click();
  const list = dash.locator('[data-testid="verified-run-unverified-list"]');
  await expect(list.locator('[data-testid="verified-run-unverified-row"]')).toHaveText(["MOD-2"]);
  await step(page, null, "verified-run-after-deploy", { description: "only the changed element is unverified" });
  await expect(dash).toHaveScreenshot("verified-run-partial.png", { maxDiffPixelRatio: 0.05 });
});

test("S54 aspect without operations shows n/a under Verified (run) @design-text-verified-run-na", async ({ page }) => {
  await stubTool(page, "run_metrics", metricsOf({ verified_run_ratio: null, verified_run_na: true }));
  const dash = await openModules(page);
  const cell = dash.locator('[data-testid="aspect-verified-run"]');
  await expect(cell).toHaveText(uiLabel("dashVerifiedRunNa"));
  await expect(cell).not.toHaveText(/\d+\s?%/);
  await step(page, null, "verified-run-na", { description: "n/a — no operations" });
});

test("S54 Metrics heading names the aspect @design-text-metrics-heading", async ({ page }) => {
  await openModules(page);
  const heading = page.locator('[data-testid="metrics-heading"]');
  if (!(await heading.isVisible())) await page.locator('[data-spec-id="WID-008"] button', { hasText: /^Metrics$/ }).click();
  await expect(heading).toHaveText(uiLabel("metricsHeadingAspect").replace("{aspect}", "modules"));
  await step(page, null, "metrics-heading", { description: "Metrics heading with the aspect" });
});

test("S54 header tooltips open on Tab focus and on value-cell hover @design-text-tooltip", async ({ page }) => {
  const dash = await openModules(page);
  const header = dash.locator("th", { hasText: uiLabel("dashColVerifiedDesign") });
  const tip = page.locator('[role="tooltip"]');
  const text = uiLabel("dashVerifiedDesignTip");

  await header.focus();
  await expect(tip).toHaveText(text);
  await expect(header).toHaveAttribute("aria-describedby", /.+/);
  await page.keyboard.press("Escape");
  await expect(tip).toHaveCount(0);

  await dash.locator('[data-testid="aspect-verified-design"]').first().hover();
  await expect(tip).toBeVisible();
});
