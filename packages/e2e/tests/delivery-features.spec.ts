import { expect, type Page, type Route } from "@playwright/test";
import { test } from "./console-guard.js";
import { openView, step } from "./helpers.js";

/**
 * Delivery «Features» tab: one row per open source, row expansion, filters with
 * the Done today fold, and the folded Backlog with Start. The board answer is
 * stubbed so the rows are known.
 *
 * @implements CON-170
 * @implements CON-171
 * @implements CON-172
 * @implements CON-173
 * @implements CON-174
 * @implements CON-206
 * @implements DSC-039
 */
const row = (element: string, source: string | null, over: Record<string, unknown> = {}) => ({
  element, source, plan: null, where_now: { state: "waiting" }, last_plan_event: null, title: `Title ${element}`,
  next_step: "claim_task", question_id: null, ...over,
});

type Lane = { lane: string; rows: ReturnType<typeof row>[] };

const defaultLanes = (approved: boolean): Lane[] => {
  const now = new Date().toISOString();
  return [
    { lane: "coding", rows: [row("COM-E1", "SRC-E1"), row("COM-E1B", "SRC-E1", { status: "confirmed" })] },
    { lane: "testing", rows: [row("COM-E5", "SRC-E5", { title: "Feature two" }), row("COM-E2", "SRC-BUG-E2", { title: "Bug two", source_kind: "bug" }), row("COM-E3", "SRC-E3", { status: "confirmed", confirmed_at: now })] },
    { lane: "analysis", rows: [row("SRC-E4", "SRC-E4", { title: "Backlog one", owner_approved: approved })] },
  ];
};

async function stubBoard(page: Page, lanes: (approved: boolean) => Lane[] = defaultLanes): Promise<{ approved: () => boolean }> {
  let approved = false;
  const ranks: Record<string, number | null> = {};
  const paused = new Set<string>();
  const reply = (route: Route, id: unknown, payload: unknown) =>
    route.fulfill({ contentType: "application/json", json: { jsonrpc: "2.0", id, result: { content: [{ type: "text", text: JSON.stringify(payload) }] } } });
  await page.route("**/mcp", async (route) => {
    const body = route.request().postDataJSON();
    const name = body?.params?.name;
    const args = body?.params?.arguments ?? {};
    const currentLanes = lanes(approved).map((l) => ({
      ...l,
      rows: l.rows.map((r) => {
        const sid = typeof r.source === "string" ? r.source : "";
        return {
          ...r,
          ...(sid && sid in ranks ? { owner_rank: ranks[sid] } : {}),
          ...(sid && paused.has(sid) ? { owner_paused: true } : {}),
        };
      }),
    }));
    if (name === "delivery_board") {
      return reply(route, body.id, {
        available: true, window: "7d", stand: {},
        lanes: currentLanes.map((l) => ({ ...l, count: l.rows.length })),
      });
    }
    if (name === "read_element") {
      const eid = String(args.element_id ?? "");
      const match = currentLanes.flatMap((l) => l.rows).find((r) => r.source === eid);
      if (match) {
        return reply(route, body.id, {
          id: eid,
          aspect: "sources",
          element_type: "source",
          title: match.title ?? eid,
          status: "reviewed",
          derived_from: [],
          children: [],
          relationships: {},
          attributes: {
            ...(eid in ranks && ranks[eid] != null ? { owner_rank: ranks[eid] } : {}),
            ...(paused.has(eid) ? { owner_paused: true } : {}),
          },
        });
      }
    }
    if (name === "write_element") {
      const id = String(args.id ?? "");
      const attrs = (args.attributes ?? {}) as Record<string, unknown>;
      if (id === "SRC-E4" && attrs.owner_approved === true) approved = true;
      if ("owner_rank" in attrs) {
        ranks[id] = typeof attrs.owner_rank === "number" ? attrs.owner_rank : null;
      } else if (id in ranks) {
        ranks[id] = null;
      }
      if ("owner_paused" in attrs) {
        if (attrs.owner_paused) paused.add(id);
        else paused.delete(id);
      }
      return reply(route, body.id, { status: "ok" });
    }
    return route.fallback();
  });
  return { approved: () => approved };
}

/** Collects console errors and error toasts; asserted empty at the end of a scenario. */
function watchErrors(page: Page): () => Promise<string[]> {
  const errors: string[] = [];
  page.on("console", (m) => { if (m.type() === "error") errors.push(m.text()); });
  page.on("pageerror", (e) => errors.push(e.message));
  return async () => [
    ...errors,
    ...(await page.locator('[role="alert"]:not(#__next-route-announcer__), [data-testid*="toast"]').allInnerTexts()),
  ];
}

async function openFeatures(page: Page): Promise<void> {
  await openView(page, "board");
  await page.getByTestId("delivery-tab-features").click();
  await expect(page.getByTestId("features-table")).toBeVisible();
}

test("CON-170 CON-171: Features table has a row per open source @delivery-features-table", async ({ page }) => {
  const errors = watchErrors(page);
  const now = new Date().toISOString();
  await stubBoard(page, (approved) => [
    {
      lane: "coding",
      rows: [
        row("COM-E1", "SRC-E1", { source_kind: "feature", owner_approved: true }),
        row("COM-E1B", "SRC-E1", { source_kind: "feature", owner_approved: true, status: "confirmed" }),
        row("COM-T1", "SRC-TECH-E6", { title: "Operator technical task", source_kind: "technical" }),
        row("KPI-E1", null, { title: "KPI metric" }),
        row("delivery-coordinator", null, { title: "Delivery coordinator" }),
        row("breaker:PLAN-E1", "", { title: "Circuit breaker" }),
      ],
    },
    {
      lane: "testing",
      rows: [
        row("COM-E5", "SRC-E5", { title: "Feature two", source_kind: "feature", owner_approved: true }),
        row("COM-E2", "SRC-BUG-E2", { title: "Bug two", source_kind: "bug" }),
        row("COM-C1", "SRC-CHK-E7", { title: "Check seven", source_kind: "check" }),
        row("SRC-CHK-E8", "SRC-CHK-E8", { title: "Confirmed source SRC-E1 has open elements COM-E1" }),
        row("COM-E3", "SRC-E3", { source_kind: "feature", status: "confirmed", confirmed_at: now }),
      ],
    },
    { lane: "analysis", rows: [row("SRC-E4", "SRC-E4", { title: "Backlog one", source_kind: "feature", owner_approved: approved })] },
  ]);
  await openFeatures(page);
  await expect(page.getByTestId("delivery-tabs")).toHaveText(/Features\s*Board\s*Burndown\s*Benchmark/);
  const table = page.getByTestId("features-table");
  await expect(table.locator("thead th")).toHaveText(
    ["#", "Feature", "Stage", "Progress", "Where now", "Waits for", ""],
  );
  // Approved feature sources only: bugs, technical sources, checks, backlog and sourceless elements are excluded.
  const rows = page.getByTestId("features-row");
  await expect(rows).toHaveCount(2);
  expect(await rows.evaluateAll((rs) => rs.map((el) => el.getAttribute("data-feature")))).toEqual(["SRC-E1", "SRC-E5"]);
  for (const excluded of ["SRC-BUG-E2", "SRC-TECH-E6", "SRC-CHK-E7", "SRC-CHK-E8", "SRC-E4", "KPI-E1", "delivery-coordinator", "breaker:PLAN-E1"]) {
    await expect(table.locator(`[data-feature="${excluded}"]`)).toHaveCount(0);
    await expect(table).not.toContainText(excluded);
  }
  const r = page.locator('[data-feature="SRC-E1"]');
  await expect(r.getByTestId("features-rank")).toHaveText("1");
  await expect(r.getByTestId("features-id")).toHaveText("SRC-E1");
  await expect(r.getByTestId("features-title")).toContainText("Title COM-E1");
  await expect(r.getByTestId("features-stage")).toHaveText("Coding");
  await expect(r.getByTestId("features-progress")).toContainText("1 of 2");
  await expect(r.getByTestId("features-progress-bar")).toBeVisible();
  await expect(r.getByTestId("features-where-now")).toHaveText("Waiting");
  await expect(r.getByTestId("features-waits-for")).toHaveText("—");
  await expect(r.getByTestId("features-menu")).toBeVisible();
  await step(page, null, "delivery-features-table");
  expect(await errors(), "no console error or error toast").toEqual([]);
});

test("DSC-039: the owner follows the six steps of the Features scenario @delivery-features-scenario", async ({ page }) => {
  const errors = watchErrors(page);
  const stub = await stubBoard(page);
  // 1. Open the Delivery tab and choose Features.
  await openFeatures(page);
  // 2. One row per open source with rank, ID and title, stage, progress, where now, waits for.
  const r = page.locator('[data-feature="SRC-E1"]');
  await expect(page.getByTestId("features-row")).toHaveCount(2);
  for (const id of ["features-rank", "features-title", "features-stage", "features-progress", "features-where-now", "features-waits-for"]) {
    await expect(r.getByTestId(id)).toBeVisible();
  }
  // 3. Expand a row to see its elements.
  await r.click();
  await expect(page.getByTestId("features-element")).toHaveCount(2);
  // 4. Filter by Show, Type and search.
  await page.getByTestId("features-type").selectOption("bug");
  await expect(page.getByTestId("features-row")).toHaveCount(1);
  await page.getByTestId("features-type").selectOption("all");
  await page.getByTestId("features-search").fill("E1");
  await expect(page.getByTestId("features-row")).toHaveCount(1);
  await page.getByTestId("features-search").fill("");
  await page.getByTestId("features-show").selectOption("all");
  await expect(page.getByTestId("features-done-today")).toContainText("Done today (1)");
  // 5. Open the folded Backlog and press Start.
  await page.getByTestId("features-backlog").locator("summary").click();
  await page.getByTestId("features-start").click();
  await expect(page.locator('[data-feature="SRC-E4"]')).toBeVisible();
  expect(stub.approved()).toBe(true);
  // 6. Click a title to open the feature's Path tab.
  await page.locator('[data-feature="SRC-E1"]').getByTestId("features-title").click();
  await expect(page.getByTestId("delivery-breadcrumb")).toContainText("SRC-E1");
  await page.getByTestId("inspector-tab-path").click();
  await expect(page.getByTestId("path-tab")).toBeVisible();
  await step(page, null, "delivery-features-scenario");
  expect(await errors(), "no console error or error toast").toEqual([]);
});

test("CON-172: row expands to elements, title opens the path @delivery-features-expand", async ({ page }) => {
  const consoleErrors: string[] = [];
  page.on("console", (msg) => { if (msg.type() === "error") consoleErrors.push(msg.text()); });
  page.on("pageerror", (err) => consoleErrors.push(err.message));
  await stubBoard(page);
  await openFeatures(page);
  const feature = page.locator('[data-feature="SRC-E1"]');
  await expect(page.getByTestId("features-element")).toHaveCount(0);
  await feature.click();
  const elements = page.getByTestId("features-element");
  await expect(elements).toHaveCount(2);
  // Same facts as the Board card: lane, plan and next step.
  const first = elements.filter({ hasText: "COM-E1" }).first();
  await expect(first).toContainText("coding");
  expect((await first.locator("td").nth(2).innerText()).trim()).not.toBe("");
  expect((await first.locator("td").nth(3).innerText()).trim()).not.toBe("");
  expect((await first.locator("td").nth(4).innerText()).trim()).not.toBe("");
  await step(page, null, "delivery-features-expand");
  await feature.getByTestId("features-title").click();
  await expect(page.getByTestId("delivery-breadcrumb")).toContainText("SRC-E1");
  await step(page, null, "delivery-features-expand-path");
  expect(consoleErrors, "no console error").toEqual([]);
});

test("CON-173: Show, Type and search narrow rows, Done today folds @delivery-features-filters", async ({ page }) => {
  const errors = watchErrors(page);
  const now = new Date().toISOString();
  const earlier = new Date(Date.now() - 2 * 24 * 3600 * 1000).toISOString();
  await stubBoard(page, () => [
    { lane: "coding", rows: [
      row("COM-E1", "SRC-E1", { title: "Feature one" }),
      row("COM-T1", "SRC-TECH-E6", { title: "Tech six", source_kind: "technical" }),
    ] },
    { lane: "testing", rows: [
      row("COM-E5", "SRC-E5", { title: "Feature two" }),
      row("COM-E2", "SRC-BUG-E2", { title: "Bug two", source_kind: "bug" }),
      row("COM-C1", "SRC-CHK-E7", { title: "Check seven", source_kind: "check" }),
      row("COM-E3", "SRC-E3", { title: "Finished today", status: "confirmed", confirmed_at: now }),
      row("COM-E8", "SRC-E8", { title: "Finished earlier", status: "confirmed", confirmed_at: earlier }),
    ] },
  ]);
  await openFeatures(page);
  // Default view: open feature sources only; finished-today feature folded and collapsed.
  await expect(page.getByTestId("features-row")).toHaveCount(2);
  await expect(page.locator('[data-feature="SRC-E1"]')).toBeVisible();
  await expect(page.locator('[data-feature="SRC-E5"]')).toBeVisible();
  await expect(page.getByTestId("features-done-today")).toHaveText("Done today (1)");
  await expect(page.locator('[data-feature="SRC-E3"]')).toHaveCount(0);
  // Type filter switches between feature, bug, technical, check and all.
  await page.getByTestId("features-type").selectOption("bug");
  await expect(page.getByTestId("features-row")).toHaveCount(1);
  await expect(page.locator('[data-feature="SRC-BUG-E2"]')).toBeVisible();
  await page.getByTestId("features-type").selectOption("technical");
  await expect(page.getByTestId("features-row")).toHaveCount(1);
  await expect(page.locator('[data-feature="SRC-TECH-E6"]')).toBeVisible();
  await page.getByTestId("features-type").selectOption("check");
  await expect(page.getByTestId("features-row")).toHaveCount(1);
  await expect(page.locator('[data-feature="SRC-CHK-E7"]')).toBeVisible();
  await page.getByTestId("features-type").selectOption("all");
  await expect(page.getByTestId("features-row")).toHaveCount(5);
  // Search narrows by ID and by title.
  await page.getByTestId("features-search").fill("E1");
  await expect(page.getByTestId("features-row")).toHaveCount(1);
  await expect(page.locator('[data-feature="SRC-E1"]')).toBeVisible();
  await page.getByTestId("features-search").fill("Feature two");
  await expect(page.getByTestId("features-row")).toHaveCount(1);
  await expect(page.locator('[data-feature="SRC-E5"]')).toBeVisible();
  await page.getByTestId("features-search").fill("");
  await expect(page.getByTestId("features-row")).toHaveCount(5);
  // Stage filter narrows by stage.
  await page.getByTestId("features-stage-filter").selectOption("Coding");
  await expect(page.getByTestId("features-row")).toHaveCount(2);
  await page.getByTestId("features-stage-filter").selectOption("all");
  await expect(page.getByTestId("features-row")).toHaveCount(5);
  // Show filter narrows between Open, Done and All while Done today stays folded.
  await page.getByTestId("features-show").selectOption("done");
  await expect(page.getByTestId("features-row")).toHaveCount(1);
  await expect(page.locator('[data-feature="SRC-E8"]')).toBeVisible();
  await expect(page.getByTestId("features-done-today")).toHaveText("Done today (1)");
  await page.getByTestId("features-show").selectOption("all");
  await expect(page.getByTestId("features-row")).toHaveCount(6);
  await expect(page.getByTestId("features-done-today")).toHaveText("Done today (1)");
  await step(page, null, "delivery-features-filters");
  expect(await errors(), "no console error or error toast").toEqual([]);
});

test("CON-174: Start approves a backlog source @delivery-features-backlog", async ({ page }) => {
  const stub = await stubBoard(page);
  await openFeatures(page);
  await page.getByTestId("features-backlog").locator("summary").click();
  await expect(page.getByTestId("features-backlog-item")).toHaveCount(1);
  expect(stub.approved()).toBe(false);
  await page.getByTestId("features-start").click();
  await expect(page.locator('[data-feature="SRC-E4"]')).toBeVisible();
  expect(stub.approved()).toBe(true);
  await step(page, null, "delivery-features-backlog");
});

test("CON-174: old unapproved drafts sit only in the collapsed Backlog @delivery-features-backlog-collapsed", async ({ page }) => {
  const errors = watchErrors(page);
  const old = "2025-01-10T00:00:00Z";
  await stubBoard(page, () => [
    { lane: "coding", rows: [row("COM-A1", "SRC-A1")] },
    { lane: "analysis", rows: [
      row("SRC-DRAFT-1", "SRC-DRAFT-1", { owner_approved: false, created_at: old }),
      row("SRC-DRAFT-2", "SRC-DRAFT-2", { owner_approved: false, created_at: old }),
    ] },
  ]);
  await openFeatures(page);
  const table = page.getByTestId("features-table");
  await expect(page.getByTestId("features-row")).toHaveCount(1);
  await expect(table.locator('[data-feature="SRC-DRAFT-1"], [data-feature="SRC-DRAFT-2"]')).toHaveCount(0);
  const backlog = page.getByTestId("features-backlog");
  expect(await backlog.getAttribute("open"), "Backlog is collapsed by default").toBeNull();
  await expect(backlog.locator("summary")).toHaveText("Backlog (2)");
  await expect(backlog.getByTestId("features-backlog-item")).toHaveCount(2);
  await expect(backlog.getByTestId("features-start").first()).toBeHidden();
  await backlog.locator("summary").click();
  await expect(backlog.getByTestId("features-backlog-item").filter({ hasText: "SRC-DRAFT-1" })).toBeVisible();
  await expect(backlog.getByTestId("features-start")).toHaveCount(2);
  await expect(backlog.getByTestId("features-start").first()).toBeVisible();
  await step(page, null, "delivery-features-backlog-collapsed");
  expect(await errors(), "no console error or error toast").toEqual([]);
});

test("CON-173: finished features of the day fold into a collapsed Done today (N) @delivery-features-done-today", async ({ page }) => {
  const errors = watchErrors(page);
  const now = new Date().toISOString();
  const yesterday = new Date(Date.now() - 2 * 24 * 3600 * 1000).toISOString();
  await stubBoard(page, () => [
    { lane: "coding", rows: [row("COM-A1", "SRC-A1")] },
    { lane: "testing", rows: [
      row("COM-D1", "SRC-D1", { status: "confirmed", confirmed_at: now }),
      row("COM-D2", "SRC-D2", { status: "confirmed", confirmed_at: now }),
      row("COM-D3", "SRC-D3", { status: "confirmed", confirmed_at: yesterday }),
      row("COM-DB1", "SRC-BUG-D1", { source_kind: "bug", status: "confirmed", confirmed_at: now }),
    ] },
  ]);
  await openFeatures(page);
  const fold = page.getByTestId("features-done-today");
  await expect(fold).toHaveText("Done today (2)");
  await expect(page.locator('[data-feature="SRC-D1"], [data-feature="SRC-D2"]')).toHaveCount(0);
  await fold.click();
  await expect(page.locator('[data-feature="SRC-D1"]')).toBeVisible();
  await expect(page.locator('[data-feature="SRC-D2"]')).toBeVisible();
  await expect(page.locator('[data-feature="SRC-D3"]')).toHaveCount(0);
  await expect(page.locator('[data-feature="SRC-BUG-D1"]')).toHaveCount(0);
  await step(page, null, "delivery-features-done-today");
  expect(await errors(), "no console error or error toast").toEqual([]);
});

test("CON-206: owner rank first, then wave, severity, age; untitled source shows its first line @delivery-features-order", async ({ page }) => {
  const errors = watchErrors(page);
  await stubBoard(page, () => [
    { lane: "coding", rows: [
      row("SRC-O1", "SRC-O1", { wave: 3, severity: "critical", created_at: "2025-01-01T00:00:00Z" }),
      row("COM-O2", "SRC-O2", { wave: 1, severity: "low", created_at: "2026-01-01T00:00:00Z" }),
      row("COM-O3", "SRC-O3", { wave: 1, severity: "critical", created_at: "2026-03-01T00:00:00Z" }),
      row("COM-O4", "SRC-O4", { wave: 1, severity: "critical", created_at: "2026-02-01T00:00:00Z" }),
      row("SRC-T", "SRC-T", { title: null, text: "\nFirst line of the text\nsecond line", wave: 4 }),
      row("SRC-R", "SRC-R", { owner_rank: 5, wave: 9, severity: "low" }),
    ] },
  ]);
  await openFeatures(page);
  const ids = page.getByTestId("features-row");
  await expect(ids).toHaveCount(6);
  // Ranked first; wave decides, then severity, then age (older first); the id never does.
  expect(await ids.evaluateAll((rs) => rs.map((r) => r.getAttribute("data-feature")))).toEqual(
    ["SRC-R", "SRC-O4", "SRC-O3", "SRC-O2", "SRC-O1", "SRC-T"],
  );
  const untitled = page.locator('[data-feature="SRC-T"]').getByTestId("features-title");
  await expect(untitled).toContainText("First line of the text");
  await expect(untitled).not.toContainText("second line");
  await step(page, null, "delivery-features-order");
  expect(await errors(), "no console error or error toast").toEqual([]);
});

for (const width of [1440, 1100]) {
  test(`CON-170: columns, order, no horizontal scroll at ${width} px, also after Raise @delivery-features-layout`, async ({ page }) => {
    const errors = watchErrors(page);
    await stubBoard(page);
    await page.setViewportSize({ width, height: 900 });
    await openFeatures(page);
    const noHScroll = async () => {
      const m = await page.getByTestId("features-table").evaluate((t) => {
        const box = t.getBoundingClientRect();
        const doc = document.documentElement;
        let p = t.parentElement;
        let clipped = false;
        while (p) { if (p.scrollWidth > p.clientWidth + 1 && getComputedStyle(p).overflowX !== "visible") clipped = true; p = p.parentElement; }
        return { left: box.left, right: box.right, vw: doc.clientWidth, docOverflow: doc.scrollWidth - doc.clientWidth, clipped };
      });
      expect(m.docOverflow, "page has no horizontal scroll").toBeLessThanOrEqual(0);
      expect(m.clipped, "no ancestor scrolls horizontally").toBe(false);
      expect(m.left, "main-area padding kept on the left").toBeGreaterThan(0);
      expect(m.right, "table inside the view").toBeLessThanOrEqual(m.vw);
    };
    // Columns in the specified order; Cost and Lead time are absent while no row has data.
    await expect(page.getByTestId("features-table").locator("thead th")).toHaveText(
      ["#", "Feature", "Stage", "Progress", "Where now", "Waits for", ""],
    );
    await expect(page.getByTestId("features-cost")).toHaveCount(0);
    await expect(page.getByTestId("features-lead-time")).toHaveCount(0);
    const featureOrder = () => page.getByTestId("features-row").evaluateAll((rs) => rs.map((r) => r.getAttribute("data-feature")));
    expect(await featureOrder()).toEqual(["SRC-E1", "SRC-E5"]);
    const table = page.getByTestId("features-table");
    await expect(table.locator('[data-feature="SRC-E1"]').getByTestId("features-waits-for")).toHaveText("—");
    await expect(table).not.toContainText("n/a");
    await expect(table).not.toContainText("Phase: incoming");
    await expect(table).not.toContainText("Phase:");
    await noHScroll();
    await step(page, null, `delivery-features-layout-${width}`);
    // Raise the second row one step; the table keeps fitting and the Feature column stays visible.
    const second = page.getByTestId("features-row").nth(1);
    const id = await second.getAttribute("data-feature");
    await second.getByTestId("features-menu").locator("summary").click();
    await second.getByTestId("features-menu-raise").click();
    await expect(page.getByTestId("features-priority-notice")).toBeVisible();
    await expect.poll(featureOrder).toEqual(["SRC-E5", "SRC-E1"]);
    await expect(page.locator(`[data-feature="${id}"]`).getByTestId("features-id")).toBeVisible();
    await expect(page.getByTestId("features-table").locator("thead th").nth(1)).toBeVisible();
    await expect(table).not.toContainText("n/a");
    await noHScroll();
    await step(page, null, `delivery-features-layout-${width}-raised`);
    expect(await errors(), "no console error or error toast").toEqual([]);
  });
}
