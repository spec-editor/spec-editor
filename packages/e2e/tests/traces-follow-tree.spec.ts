import { expect, type Locator, type Page } from "@playwright/test";
import { test } from "./console-guard.js";
import { mcpCallTool, openElementViewByUrl, readPorts, selectFromElementTree, step } from "./helpers.js";

/**
 * The Traces screen follows the left tree: a tree click rescopes it without leaving
 * view=trace, the tree filter narrows the columns, the inspector follows the
 * remaining scope, nothing selected shows the aspect diagram, and a chain reaches code and tests.
 *
 * @implements WID-126
 * @implements WID-127
 * @implements WID-077
 * @implements WID-135
 * @implements WID-136
 * @implements SCR-006
 */

async function openTraces(page: Page, elementId?: string) {
  await page.setViewportSize({ width: 1440, height: 900 });
  await openElementViewByUrl(page, { elementId, time: "design", media: "image", view: "trace" });
}

async function methodologyAspects(): Promise<string[]> {
  const m = JSON.parse(await mcpCallTool(readPorts().mcpPort, "get_methodology", {})) as { aspects: { name: string }[] };
  return m.aspects.map((a) => a.name).filter((n) => n !== "sources");
}

/** Console errors and error toasts seen by the page, for the no-error assertion. */
function watchErrors(page: Page): string[] {
  const seen: string[] = [];
  page.on("console", (msg) => { if (msg.type() === "error") seen.push(msg.text()); });
  page.on("pageerror", (err) => seen.push(String(err)));
  return seen;
}

async function expectNoErrors(page: Page, seen: string[]) {
  expect(seen).toEqual([]);
  await expect(page.locator('[data-testid*="toast"][data-kind="error"], [data-testid="traces-aspect-error"]')).toHaveCount(0);
}

/** Raw ISO values held in the tooltips of a table column (the part before the relative age). */
async function isoTitles(table: Locator, nth: number): Promise<string[]> {
  const titles = await table.locator(`tbody tr td:nth-child(${nth})`).evaluateAll((els) => els.map((e) => e.getAttribute("title") ?? ""));
  return titles.map((t) => t.split(" (")[0]);
}

const byTime = (a: string, b: string) => (Date.parse(a) || 0) - (Date.parse(b) || 0);

async function cardIds(page: Page): Promise<string[]> {
  const workspace = page.getByTestId("trace-workspace");
  return workspace.locator('[data-testid^="trace-card-"]').evaluateAll((els) => els.map((e) => e.getAttribute("data-testid")!.replace("trace-card-", "")).sort());
}

test("a tree click and the tree filter scope the traces and the inspector follows @traces-follow-tree", async ({ page }) => {
  test.setTimeout(120_000);
  await openTraces(page, "MOD-1");
  await expect(page.getByTestId("trace-workspace")).toBeVisible({ timeout: 30_000 });

  // A tree click keeps the Traces screen and scopes it like element=<id>.
  await page.locator(".tree-search input").fill("");
  await selectFromElementTree(page, "SRC-BUG-1");
  await expect(page).toHaveURL(/view=trace/);
  await expect(page.getByTestId("view-trace")).toBeVisible();
  await expect(page.getByTestId("view-atlas")).toHaveCount(0);
  await expect.poll(() => cardIds(page), { timeout: 30_000 }).toEqual(["IMP-1", "MOD-1", "SRC-BUG-1", "TC-1"]);
  await step(page, null, "traces scoped by tree click");

  // The selected source opens in the shared inspector without narrowing its chain.
  const inspector = page.getByRole("complementary", { name: "Selection inspector" });
  await expect(inspector).toContainText("SRC-BUG-1", { timeout: 15_000 });
  await step(page, null, "traces inspector follows the tree");
});

test("the tree filter alone narrows the columns to matching chains @traces-follow-tree-filter", async ({ page }) => {
  test.setTimeout(120_000);
  await openTraces(page);
  await expect(page.getByTestId("traces-aspect-diagram")).toBeVisible({ timeout: 30_000 });
  await page.locator(".tree-search input").fill("MOD-1");
  const workspace = page.getByTestId("trace-workspace");
  await expect(workspace.getByTestId("trace-card-MOD-1")).toBeVisible({ timeout: 30_000 });
  // TC-2 is disconnected: a text filter must not show the whole snapshot.
  await expect(workspace.getByTestId("trace-card-TC-2")).toHaveCount(0);
  const selected = workspace.locator('.trace-card-main[aria-pressed="true"]');
  await expect(selected).toHaveCount(1);
  const first = await selected.locator("code").innerText();
  await expect(page.getByRole("complementary", { name: "Selection inspector" })).toContainText(first, { timeout: 15_000 });
  await expect(page).toHaveURL(/view=trace/);
  await expect(page).not.toHaveURL(/[?&]element=/);
  await step(page, null, "traces narrowed by tree filter");
});

test("a trace path continues from the component to code and tests @traces-code-tests", async ({ page }) => {
  test.setTimeout(120_000);
  await openTraces(page, "MOD-1");
  const workspace = page.getByTestId("trace-workspace");
  await expect(workspace).toBeVisible({ timeout: 30_000 });
  const inspector = page.getByRole("complementary", { name: "Selection inspector" });
  for (const [level, id] of [["component", "MOD-1"], ["code", "IMP-1"], ["test", "TC-1"]]) {
    const card = workspace.getByTestId(`trace-column-${level}`).getByTestId(`trace-card-${id}`);
    await expect(card).toBeVisible({ timeout: 15_000 });
    await card.locator(".trace-card-main").click();
    await expect(inspector).toContainText(id);
    await expect(page).toHaveURL(/[?&]element=MOD-1(&|$)/);
  }
  await expect(workspace).not.toContainText(/no continuation/i);
  await step(page, null, "traces path reaches code and tests");
});

test("with nothing selected Traces shows the aspect diagram, and a selection replaces it @traces-empty-prompt", async ({ page }) => {
  test.setTimeout(120_000);
  await openTraces(page);
  await expect(page.getByTestId("traces-aspect-diagram")).toBeVisible({ timeout: 30_000 });
  await expect(page.getByTestId("trace-workspace")).toHaveCount(0);
  await expect(page.locator(".react-flow")).toHaveCount(0);
  await expect(page).toHaveURL(/view=trace/);
  await step(page, null, "traces aspect diagram instead of prompt");
  await openTraces(page, "MOD-1");
  await expect(page.getByTestId("trace-workspace")).toBeVisible({ timeout: 30_000 });
  await expect(page.getByTestId("traces-aspect-diagram")).toHaveCount(0);
  await step(page, null, "selection replaces the aspect diagram");
});

test("with nothing selected Traces draws one stacked bar per aspect in methodology order with a legend, tooltips and fixed colours @traces-stacked-bars", async ({ page }) => {
  test.setTimeout(120_000);
  const errors = watchErrors(page);
  await openTraces(page);
  const diagram = page.getByTestId("traces-aspect-diagram");
  await expect(diagram).toBeVisible({ timeout: 30_000 });
  const bars = diagram.locator('[data-testid^="traces-bar-"]');
  const names = await bars.evaluateAll((els) => els.map((e) => e.getAttribute("data-testid")!.replace("traces-bar-", "")));
  const order = await methodologyAspects();
  expect(names).toEqual(order);
  const tops = await bars.evaluateAll((els) => els.map((e) => e.getBoundingClientRect().top));
  for (let i = 1; i < tops.length; i++) expect(tops[i]).toBeGreaterThan(tops[i - 1]);
  const segments = await diagram.locator('[data-testid^="traces-segment-"]:not([data-testid^="traces-segment-table"])').evaluateAll((els) => els.map((e) => ({
    type: e.getAttribute("data-type")!,
    count: Number(e.getAttribute("data-count")),
    title: e.getAttribute("data-tip")!,
    color: getComputedStyle(e).backgroundColor,
  })));
  expect(segments.length).toBeGreaterThan(1);
  const colours = new Map<string, string>();
  for (const s of segments) {
    expect(s.count).toBeGreaterThan(0);
    expect(s.title).toBe(`${s.type === "missing" ? "missing link" : s.type}: ${s.count}`);
    expect(colours.get(s.type) ?? s.color).toBe(s.color);
    colours.set(s.type, s.color);
  }
  // TC-2 is disconnected, so some bar carries a red missing-link segment apart from the typed ones.
  expect(colours.has("missing")).toBe(true);
  const typed = [...colours].filter(([t]) => t !== "missing").map(([, c]) => c);
  expect(typed).not.toContain(colours.get("missing"));
  expect(new Set(typed).size).toBe(typed.length);
  const legend = await diagram.locator('[data-testid^="traces-legend-"]').evaluateAll((els) => els.map((e) => e.getAttribute("data-testid")!.replace("traces-legend-", "")));
  expect(legend.sort()).toEqual([...colours.keys()].sort());
  await expect(page.getByTestId("trace-workspace")).toHaveCount(0);
  await step(page, null, "traces stacked bars");
  await expectNoErrors(page, errors);
});

test("a hovered segment shows its type and count, the legend covers every segment colour and a type keeps its fill in every bar @traces-stacked-legend-tooltip", async ({ page }) => {
  test.setTimeout(120_000);
  const errors = watchErrors(page);
  await openTraces(page);
  const diagram = page.getByTestId("traces-aspect-diagram");
  await expect(diagram).toBeVisible({ timeout: 30_000 });
  const segmentsSel = '[data-testid^="traces-segment-"]:not([data-testid^="traces-segment-table"])';
  const segments = await diagram.locator(segmentsSel).evaluateAll((els) => els.map((e) => ({
    testid: e.getAttribute("data-testid")!,
    bar: e.closest('[data-testid^="traces-bar-"]')!.getAttribute("data-testid")!,
    type: e.getAttribute("data-type")!,
    count: Number(e.getAttribute("data-count")),
    fill: getComputedStyle(e).backgroundColor,
  })));
  expect(segments.length).toBeGreaterThan(1);

  // Hovering a segment opens the shared tooltip with the type and the count.
  for (const s of [segments[0], segments.find((x) => x.type === "missing")!]) {
    await diagram.getByTestId(s.testid).hover();
    const tooltip = page.getByRole("tooltip");
    await expect(tooltip).toHaveText(`${s.type === "missing" ? "missing link" : s.type}: ${s.count}`);
    await diagram.hover({ position: { x: 4, y: 4 } });
    await expect(tooltip).toHaveCount(0);
  }

  // One fill per type across every bar, and some type does occur in more than one bar.
  const fills = new Map<string, Set<string>>();
  const bars = new Map<string, Set<string>>();
  for (const s of segments) {
    fills.set(s.type, (fills.get(s.type) ?? new Set()).add(s.fill));
    bars.set(s.type, (bars.get(s.type) ?? new Set()).add(s.bar));
  }
  for (const [type, set] of fills) expect([type, set.size]).toEqual([type, 1]);
  expect([...bars.values()].some((b) => b.size > 1)).toBe(true);

  // The legend has one entry per segment colour, swatch fill equal to the segments' fill.
  const legend = await diagram.locator('[data-testid^="traces-legend-"]').evaluateAll((els) => els.map((e) => ({
    type: e.getAttribute("data-testid")!.replace("traces-legend-", ""),
    label: (e as HTMLElement).innerText.trim(),
    fill: getComputedStyle(e.querySelector("span")!).backgroundColor,
  })));
  expect(legend.map((l) => l.type).sort()).toEqual([...fills.keys()].sort());
  for (const l of legend) {
    expect(l.label).toMatch(new RegExp(`^${l.type === "missing" ? "missing link" : l.type} \\(\\d+\\)$`));
    expect(l.fill).toBe([...fills.get(l.type)!][0]);
  }
  expect(new Set(legend.map((l) => l.fill)).size).toBe(legend.length);
  await diagram.getByTestId(segments[0].testid).hover();
  await expect(page.getByRole("tooltip")).toBeVisible();
  await step(page, null, "traces stacked legend and tooltip");
  await expectNoErrors(page, errors);
});

test("a click on a segment lists its elements in a sortable table and a row opens the inspector @traces-segment-table", async ({ page }) => {
  test.setTimeout(120_000);
  const errors = watchErrors(page);
  await openTraces(page);
  const diagram = page.getByTestId("traces-aspect-diagram");
  await expect(diagram).toBeVisible({ timeout: 30_000 });
  const segment = diagram.locator('[data-testid^="traces-segment-"][data-type="missing"]').first();
  const count = Number(await segment.getAttribute("data-count"));
  await segment.click();
  const table = diagram.getByTestId("traces-segment-table");
  await expect(table).toBeVisible();
  await expect(table.locator("th")).toHaveText([/^id/, /^title/, /^created at/, /^last modified at/]);
  const ids = async () => table.locator("tbody tr code").allInnerTexts();
  expect(await ids()).toHaveLength(count);
  const asc = await ids();
  await table.getByTestId("traces-sort-id").click();
  expect(await ids()).toEqual([...asc].reverse());
  await table.getByTestId("traces-sort-id").click();
  expect(await ids()).toEqual(asc);
  await table.getByTestId("traces-sort-title").click();
  await expect(table.locator("th").nth(1)).toHaveAttribute("aria-sort", "ascending");
  const before = await ids();
  await step(page, null, "traces segment table");
  const row = table.locator("tbody tr").first();
  const id = await row.locator("code").innerText();
  await row.click();
  await expect(page.getByTestId("right-detail-panel-host")).toContainText(id, { timeout: 15_000 });
  await expect(diagram).toBeVisible();
  await expect(table).toBeVisible();
  expect(await ids()).toEqual(before);
  await expect(table.locator("th").nth(1)).toHaveAttribute("aria-sort", "ascending");
  await expectNoErrors(page, errors);
});

test("a header click sorts the segment table cells ascending and a second click descending @traces-segment-table-order", async ({ page }) => {
  test.setTimeout(120_000);
  const errors = watchErrors(page);
  await openTraces(page);
  const diagram = page.getByTestId("traces-aspect-diagram");
  await expect(diagram).toBeVisible({ timeout: 30_000 });
  // The largest segment, so the order has rows to compare.
  const segments = await diagram.locator('[data-testid^="traces-segment-"]:not([data-testid^="traces-segment-table"])')
    .evaluateAll((els) => els.map((e) => ({ testid: e.getAttribute("data-testid")!, count: Number(e.getAttribute("data-count")) })));
  const largest = segments.reduce((a, b) => (b.count > a.count ? b : a));
  expect(largest.count).toBeGreaterThan(1);
  await diagram.getByTestId(largest.testid).click();
  const table = diagram.getByTestId("traces-segment-table");
  await expect(table.locator("tbody tr")).toHaveCount(largest.count);
  const ascending = (values: string[]) => [...values].sort((a, b) => a.localeCompare(b, undefined, { numeric: true }));
  // The table opens sorted by id, so every other column's first click is a fresh ascending sort; id comes last.
  for (const [i, column] of [[1, "title"], [2, "created"], [3, "modified"], [0, "id"]] as const) {
    const dated = column === "created" || column === "modified";
    // Date cells show DD.MM HH:MM, so they order by the raw ISO in the tooltip (CON-167).
    const cells = async () => dated ? isoTitles(table, i + 1) : table.locator(`tbody tr td:nth-child(${i + 1})`).allInnerTexts();
    const order = (values: string[]) => dated ? [...values].sort(byTime) : ascending(values);
    await table.getByTestId(`traces-sort-${column}`).click();
    await expect(table.locator("th").nth(i)).toHaveAttribute("aria-sort", "ascending");
    const asc = await cells();
    expect(asc, `${column} ascending`).toEqual(order(asc));
    await table.getByTestId(`traces-sort-${column}`).click();
    await expect(table.locator("th").nth(i)).toHaveAttribute("aria-sort", "descending");
    const desc = await cells();
    expect(desc, `${column} descending`).toEqual(order(desc).reverse());
    expect(order(desc)).toEqual(asc);
  }
  expect(new Set(await table.locator("tbody tr td:nth-child(1)").allInnerTexts()).size).toBe(largest.count);
  await step(page, null, "traces segment table order");
  await expectNoErrors(page, errors);
});

test("every Traces bar has the same full width and its segments sum to 100 percent @traces-stacked-percent", async ({ page }) => {
  test.setTimeout(120_000);
  const errors = watchErrors(page);
  await openTraces(page);
  const diagram = page.getByTestId("traces-aspect-diagram");
  await expect(diagram).toBeVisible({ timeout: 30_000 });
  const widths = await diagram.locator('[data-testid^="traces-bar-"]').evaluateAll((bars) => bars.map((b) => {
    const segs = [...b.querySelectorAll<HTMLElement>("button[data-count]")];
    return { labels: segs.map((s) => s.innerText.trim()), narrow: segs.filter((s) => s.getBoundingClientRect().width < 4).length, total: segs.reduce((n, s) => n + s.getBoundingClientRect().width, 0), shares: segs.reduce((n, s) => n + Number(s.dataset.share), 0), n: segs.length };
  }));
  const filled = widths.filter((w) => w.n > 0);
  expect(filled.length).toBeGreaterThan(1);
  for (const w of filled) {
    for (const l of w.labels) expect(l).toMatch(/\d+%$/);
    expect(w.narrow).toBe(0);
    expect(Math.abs(w.total - filled[0].total)).toBeLessThan(2);
    expect(Math.abs(w.shares - 100)).toBeLessThanOrEqual(filled[0].n + w.n);
  }
  const legendText = await diagram.getByTestId("traces-legend").innerText();
  expect(legendText).toMatch(/\(\d+\)/);
  const tip = await diagram.locator("button[data-count]").first().getAttribute("data-tip");
  expect(tip).toMatch(/: \d+$/);
  await step(page, null, "traces stacked percent");
  await expectNoErrors(page, errors);
});

test("the segment table headers carry a sort marker and hover state and rows a pointer @traces-table-affordance", async ({ page }) => {
  test.setTimeout(120_000);
  const errors = watchErrors(page);
  await openTraces(page);
  const diagram = page.getByTestId("traces-aspect-diagram");
  await expect(diagram).toBeVisible({ timeout: 30_000 });
  await diagram.locator('[data-testid^="traces-segment-"][data-type="missing"]').first().click();
  const table = diagram.getByTestId("traces-segment-table");
  await expect(table.getByTestId("traces-sort-title")).toContainText("⇅");
  const head = table.getByTestId("traces-sort-title");
  const before = await head.evaluate((e) => getComputedStyle(e).textDecorationLine);
  await head.hover();
  expect(await head.evaluate((e) => getComputedStyle(e).textDecorationLine)).not.toBe(before);
  const row = table.locator("tbody tr").first();
  expect(await row.evaluate((e) => getComputedStyle(e).cursor)).toBe("pointer");
  const rowBg = await row.evaluate((e) => getComputedStyle(e).backgroundColor);
  await row.hover();
  expect(await row.evaluate((e) => getComputedStyle(e).backgroundColor)).not.toBe(rowBg);
  await expectNoErrors(page, errors);
});

test("the segment table date columns are filled @traces-table-dates", async ({ page }) => {
  test.setTimeout(120_000);
  const errors = watchErrors(page);
  await openTraces(page);
  const diagram = page.getByTestId("traces-aspect-diagram");
  await expect(diagram).toBeVisible({ timeout: 30_000 });
  await diagram.locator('[data-testid^="traces-segment-"][data-type="missing"]').first().click();
  const table = diagram.getByTestId("traces-segment-table");
  for (const col of [3, 4]) {
    for (const text of await table.locator(`tbody tr td:nth-child(${col})`).allInnerTexts()) expect(text.trim()).not.toBe("");
  }
  await expectNoErrors(page, errors);
});

test("the missing-link segment lists only elements with neither a declared relationship nor a code binding @traces-missing-link-rule", async ({ page }) => {
  test.setTimeout(180_000);
  const errors = watchErrors(page);
  const port = readPorts().mcpPort;
  type El = { id: string; aspect: string; status?: string; relationships?: Record<string, { target: string }[]> };
  const parsed = JSON.parse(await mcpCallTool(port, "list_all_elements", {})) as { elements?: El[] } | El[];
  const all = (Array.isArray(parsed) ? parsed : parsed.elements ?? []).filter((e) => e.aspect !== "sources" && e.status !== "deprecated");
  const aspectOf = new Map(all.map((e) => [e.id, e.aspect]));
  const related = new Set<string>();
  for (const e of all) {
    for (const entries of Object.values(e.relationships ?? {})) {
      for (const r of entries) {
        if (!aspectOf.has(r.target) || aspectOf.get(r.target) === e.aspect) continue;
        related.add(e.id);
        related.add(r.target);
      }
    }
  }
  const bound = new Set<string>();
  for (const e of all) {
    const r = JSON.parse(await mcpCallTool(port, "code_bindings", { element_id: e.id })) as { bindings?: unknown[] };
    if (r.bindings?.length) bound.add(e.id);
  }

  await openTraces(page);
  const diagram = page.getByTestId("traces-aspect-diagram");
  await expect(diagram).toBeVisible({ timeout: 30_000 });
  const segments = diagram.locator('[data-testid^="traces-segment-"][data-type="missing"]');
  const n = await segments.count();
  expect(n).toBeGreaterThan(0);
  const listed: string[] = [];
  for (let i = 0; i < n; i++) {
    await segments.nth(i).click();
    const table = diagram.getByTestId("traces-segment-table");
    await expect(table).toBeVisible();
    listed.push(...(await table.locator("tbody tr code").allInnerTexts()));
  }
  expect(listed.length).toBeGreaterThan(0);
  for (const id of listed) {
    expect(bound.has(id), `${id} is bound by @implements`).toBe(false);
    expect(related.has(id), `${id} has a declared cross-aspect relationship`).toBe(false);
  }
  await step(page, null, "traces missing-link rule");
  await expectNoErrors(page, errors);
});

/** @implements CON-164 */
test("a legend entry selects a link type, dims the other segments and clears on a second click or Escape @traces-legend-select", async ({ page }, testInfo) => {
  test.setTimeout(120_000);
  const errors = watchErrors(page);
  await openTraces(page);
  const diagram = page.getByTestId("traces-aspect-diagram");
  await expect(diagram).toBeVisible({ timeout: 30_000 });
  const entries = diagram.locator('button[data-testid^="traces-legend-"]');
  const first = entries.first();
  const type = (await first.getAttribute("data-testid"))!.replace("traces-legend-", "");
  await expect(first).toHaveAttribute("aria-pressed", "false");
  expect(await first.evaluate((e) => getComputedStyle(e).cursor)).toBe("pointer");
  const opacities = async () => diagram.locator('[data-testid^="traces-segment-"][data-type]').evaluateAll((els) =>
    els.map((e) => ({ type: e.getAttribute("data-type")!, opacity: Number(getComputedStyle(e).opacity) })));
  await first.click();
  await expect(first).toHaveAttribute("aria-pressed", "true");
  for (const s of await opacities()) expect(s.opacity).toBe(s.type === type ? 1 : 0.25);
  await expect(diagram.getByTestId("traces-segment-table")).toBeVisible();
  await step(page, null, "traces legend type selected");
  await testInfo.attach("traces-legend-select", { body: await page.screenshot(), contentType: "image/png" });
  if ((await entries.count()) > 1) {
    const second = entries.nth(1);
    const other = (await second.getAttribute("data-testid"))!.replace("traces-legend-", "");
    await second.click();
    await expect(second).toHaveAttribute("aria-pressed", "true");
    await expect(first).toHaveAttribute("aria-pressed", "false");
    for (const s of await opacities()) expect(s.opacity).toBe(s.type === other ? 1 : 0.25);
    await second.click();
    await first.click();
  }
  await first.click();
  await expect(first).toHaveAttribute("aria-pressed", "false");
  for (const s of await opacities()) expect(s.opacity).toBe(1);
  await expect(diagram.getByTestId("traces-segment-table")).toHaveCount(0);
  await first.focus();
  await page.keyboard.press("Enter");
  await expect(first).toHaveAttribute("aria-pressed", "true");
  await page.keyboard.press("Escape");
  await expect(first).toHaveAttribute("aria-pressed", "false");
  for (const s of await opacities()) expect(s.opacity).toBe(1);
  await expectNoErrors(page, errors);
});

/** @implements CON-165 */
test("a legend selection lists the type's elements across aspects in a sortable table with row click @traces-legend-table", async ({ page }, testInfo) => {
  test.setTimeout(120_000);
  const errors = watchErrors(page);
  await openTraces(page);
  const diagram = page.getByTestId("traces-aspect-diagram");
  await expect(diagram).toBeVisible({ timeout: 30_000 });
  const entry = diagram.locator('button[data-testid^="traces-legend-"]').first();
  const type = (await entry.getAttribute("data-testid"))!.replace("traces-legend-", "");
  const counts = await diagram.locator(`[data-testid^="traces-segment-"][data-type="${type}"]`).evaluateAll((els) => els.map((e) => Number(e.getAttribute("data-count"))));
  await entry.click();
  const table = diagram.getByTestId("traces-segment-table");
  await expect(table).toBeVisible();
  await expect(table.locator("th")).toHaveText([/^id/, /^title/, /^created at/, /^last modified at/]);
  const ids = async () => table.locator("tbody tr code").allInnerTexts();
  const asc = await ids();
  expect(asc).toHaveLength(counts.reduce((a, b) => a + b, 0));
  await table.getByTestId("traces-sort-id").click();
  expect(await ids()).toEqual([...asc].reverse());
  await table.getByTestId("traces-sort-id").click();
  expect(await ids()).toEqual(asc);
  await testInfo.attach("traces-legend-table", { body: await page.screenshot(), contentType: "image/png" });
  const row = table.locator("tbody tr").first();
  const id = await row.locator("code").innerText();
  await row.click();
  await expect(page.getByTestId("right-detail-panel-host")).toContainText(id, { timeout: 15_000 });
  await expect(table).toBeVisible();
  await entry.click();
  await expect(diagram.getByTestId("traces-segment-table")).toHaveCount(0);
  await expectNoErrors(page, errors);
});

/** @implements CON-166 */
test("legend entries are toggle buttons reachable by keyboard with aria-pressed @traces-legend-a11y", async ({ page }, testInfo) => {
  test.setTimeout(120_000);
  const errors = watchErrors(page);
  await openTraces(page);
  const diagram = page.getByTestId("traces-aspect-diagram");
  await expect(diagram).toBeVisible({ timeout: 30_000 });
  const entries = diagram.locator('button[data-testid^="traces-legend-"]');
  const first = entries.first();
  const n = await entries.count();
  expect(await first.evaluate((e) => getComputedStyle(e).cursor)).toBe("pointer");
  for (let i = 0; i < n; i++) await expect(entries.nth(i)).toHaveAttribute("aria-pressed", "false");
  await first.focus();
  await expect(first).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(first).toHaveAttribute("aria-pressed", "true");
  for (let i = 1; i < n; i++) await expect(entries.nth(i)).toHaveAttribute("aria-pressed", "false");
  await page.keyboard.press("Space");
  await expect(first).toHaveAttribute("aria-pressed", "false");
  await page.keyboard.press("Space");
  await expect(first).toHaveAttribute("aria-pressed", "true");
  await testInfo.attach("traces-legend-a11y", { body: await page.screenshot(), contentType: "image/png" });
  await expectNoErrors(page, errors);
});

test("a Traces segment table shows both date columns as DD.MM HH:MM with ISO and age in the title and sorts by timestamp @traces-table-date-format", async ({ page }, testInfo) => {
  test.setTimeout(120_000);
  const errors = watchErrors(page);
  await openTraces(page);
  const diagram = page.getByTestId("traces-aspect-diagram");
  await expect(diagram).toBeVisible({ timeout: 30_000 });
  const segments = await diagram.locator('[data-testid^="traces-segment-"]:not([data-testid^="traces-segment-table"])')
    .evaluateAll((els) => els.map((e) => ({ testid: e.getAttribute("data-testid")!, count: Number(e.getAttribute("data-count")) })));
  const largest = segments.reduce((a, b) => (b.count > a.count ? b : a));
  await diagram.getByTestId(largest.testid).click();
  const table = diagram.getByTestId("traces-segment-table");
  await expect(table.locator("tbody tr")).toHaveCount(largest.count);
  for (const [nth, column] of [[3, "created"], [4, "modified"]] as const) {
    const cells = await table.locator(`tbody tr td:nth-child(${nth})`).evaluateAll((els) => els.map((e) => ({ text: (e as HTMLElement).innerText.trim(), title: e.getAttribute("title") ?? "" })));
    for (const c of cells) {
      if (!c.title) continue;
      expect(c.text, `${column} text`).toMatch(/^\d{2}\.\d{2} \d{2}:\d{2}$/);
      expect(c.title, `${column} title`).toMatch(/^\d{4}-\d{2}-\d{2}T\S+ \(.+\)$/);
    }
    await table.getByTestId(`traces-sort-${column}`).click();
    await expect(table.locator("th").nth(nth - 1)).toHaveAttribute("aria-sort", "ascending");
    const asc = await isoTitles(table, nth);
    expect(asc, `${column} ascending by timestamp`).toEqual([...asc].sort(byTime));
    await table.getByTestId(`traces-sort-${column}`).click();
    const desc = await isoTitles(table, nth);
    expect(desc, `${column} descending by timestamp`).toEqual([...asc].sort(byTime).reverse());
  }
  await testInfo.attach("traces-table-date-format", { body: await page.screenshot(), contentType: "image/png" });
  await expectNoErrors(page, errors);
});

/** @implements REQ-405 */
test("user opens Traces and hovers a legend: colours are distinct per relation kind and no segment says 0 @legend1430", async ({ page }, testInfo) => {
  test.setTimeout(120_000);
  const errors = watchErrors(page);
  await openTraces(page);
  const diagram = page.getByTestId("traces-aspect-diagram");
  await expect(diagram).toBeVisible({ timeout: 30_000 });
  const entries = await diagram.locator('button[data-testid^="traces-legend-"]').evaluateAll((els) => els.map((e) => ({
    label: (e as HTMLElement).innerText.trim(),
    fill: getComputedStyle(e.querySelector("span")!).backgroundColor,
  })));
  expect(entries.length).toBeGreaterThan(1);
  expect(new Set(entries.map((l) => l.fill)).size).toBe(entries.length);
  for (const l of entries) expect(l.label).not.toMatch(/\(0\)$/);
  const tips = await diagram.locator('[data-testid^="traces-segment-"][data-tip]').evaluateAll((els) => els.map((e) => e.getAttribute("data-tip")!));
  for (const t of tips) expect(t).not.toMatch(/: 0$/);
  await diagram.locator('button[data-testid^="traces-legend-"]').first().hover();
  await diagram.locator('[data-testid^="traces-segment-"][data-tip]').first().hover();
  await expect(page.getByRole("tooltip")).not.toHaveText(/: 0$/);
  await testInfo.attach("legend1430", { body: await page.screenshot(), contentType: "image/png" });
  await expectNoErrors(page, errors);
});
