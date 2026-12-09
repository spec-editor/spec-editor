import { expect, type Page, type Route } from "@playwright/test";
import { test } from "./console-guard.js";
import { openView, step } from "./helpers.js";

/**
 * owner_priority: the owner reorders the Delivery Features list by drag and by
 * the row menu, sees the Undo notice and the Priority log, and the Board lane
 * lists the same order; the priority facts show in the right panel, not on the card. The board answer
 * is stubbed; rank writes are captured.
 *
 * @implements HLS-013
 * @implements WID-143
 * @implements COM-2332
 * @implements CON-202
 */
const row = (element: string, rank: number | null, over: Record<string, unknown> = {}) => ({
  element, source: element, plan: null, where_now: { state: "waiting" }, last_plan_event: null, title: `Title ${element}`,
  next_step: "claim_task", question_id: null, owner_rank: rank, queue_position: 1, attempt: 1,
  wave: 2, severity: "high", age: "2026-11-10T09:30:00.000Z", ...over,
});

/** @implements CON-202#AC-1 — supply inspector reads for the synthetic Board cards. */
async function stub(page: Page, ranked = true): Promise<{ writes: Array<Record<string, any>>; dispatch: () => string[] }> {
  const writes: Array<Record<string, any>> = [];
  const ranks: Record<string, number | null> = { "SRC-P1": ranked ? 2 : null, "SRC-P2": ranked ? 1 : null, "SRC-P3": ranked ? 0 : null };
  const paused = new Set<string>();
  // The engine returns dispatch order and queue positions after every rank write.
  const dispatch = () =>
    Object.keys(ranks).filter((id) => !paused.has(id)).sort((a, b) => (ranks[b] ?? -Infinity) - (ranks[a] ?? -Infinity));
  const reply = (route: Route, id: unknown, payload: unknown) =>
    route.fulfill({ contentType: "application/json", json: { jsonrpc: "2.0", id, result: { content: [{ type: "text", text: JSON.stringify(payload) }] } } });
  await page.route("**/mcp", async (route) => {
    const body = route.request().postDataJSON();
    const name = body?.params?.name;
    const args = body?.params?.arguments ?? {};
    if (name === "delivery_board") {
      return reply(route, body.id, {
        available: true, window: "7d", stand: {},
        lanes: [{ lane: "coding", count: 3, rows: [...dispatch(), ...paused].map((id, i) => row(id, ranks[id], {
          owner_paused: paused.has(id), queue_position: i + 1, priority: 30 - Object.keys(ranks).indexOf(id),
          where_now: { state: "waiting", blocked_by: id === "SRC-P2" ? ["COM-W1"] : [] },
        })) }],
      });
    }
    if (name === "read_element" && String(args.element_id).startsWith("SRC-P")) {
      return reply(route, body.id, { aspect: "sources", element_type: "source", title: `Title ${args.element_id}`, derived_from: [], attributes: {} });
    }
    if (name === "load_card" && String(args.element_id).startsWith("SRC-P")) {
      return reply(route, body.id, {
        available: true, aspect: "sources", element_type: "source", title: `Title ${args.element_id}`,
        attributes: {}, relationships: {}, acceptance: [],
        own: { plan: null, tasks: [], verify: [], deploy: null },
      });
    }
    if (name === "code_bindings" && String(args.element_id).startsWith("SRC-P")) {
      return reply(route, body.id, { bindings: [] });
    }
    if (name === "write_element" && String(args.id).startsWith("SRC-P")) {
      writes.push(args);
      (args.attributes?.owner_paused ? paused.add(args.id) : paused.delete(args.id));
      if (typeof args.attributes?.owner_rank === "number") ranks[args.id] = args.attributes.owner_rank;
      return reply(route, body.id, { status: "ok" });
    }
    return route.fallback();
  });
  return { writes, dispatch };
}

const ERROR_UI = '.error-state, .toast-error, [data-testid="error-toast"]';
const cardOrder = (page: Page) =>
  page.getByTestId("delivery-lane-coding").getByTestId("delivery-row")
    .evaluateAll((els) => els.map((e) => (e.textContent ?? "").match(/SRC-P\d/)?.[0] ?? ""));
const rowMenu = (page: Page, id: string, item: string) =>
  page.locator(`[data-feature="${id}"]`).getByTestId("features-menu").locator("summary").click()
    .then(() => page.locator(`[data-feature="${id}"]`).getByTestId(`features-menu-${item}`).click());
const watchConsole = (page: Page): string[] => {
  const errors: string[] = [];
  page.on("console", (m) => { if (m.type() === "error") errors.push(m.text()); });
  page.on("pageerror", (e) => errors.push(e.message));
  return errors;
};

const order = (page: Page) => page.getByTestId("features-row").evaluateAll((els) => els.map((e) => e.getAttribute("data-feature")));

test("owner_priority: Features row menu, drag, Undo and Priority log; Board follows the order", async ({ page }) => {
  const { writes } = await stub(page);
  await openView(page, "board");
  await page.getByTestId("delivery-tab-features").click();
  await expect(page.getByTestId("features-table")).toBeVisible();
  expect(await order(page)).toEqual(["SRC-P1", "SRC-P2", "SRC-P3"]);

  const menu = (id: string, item: string) => rowMenu(page, id, item);

  await menu("SRC-P3", "top");
  await expect.poll(() => order(page)).toEqual(["SRC-P3", "SRC-P1", "SRC-P2"]);
  await expect(page.getByTestId("features-priority-notice")).toBeVisible();
  await expect(page.getByTestId("features-priority-log-item").first()).toBeAttached();

  await page.getByTestId("features-undo").click();
  await expect.poll(() => order(page)).toEqual(["SRC-P1", "SRC-P2", "SRC-P3"]);

  await menu("SRC-P2", "raise");
  await expect.poll(() => order(page)).toEqual(["SRC-P2", "SRC-P1", "SRC-P3"]);
  await menu("SRC-P2", "lower");
  await expect.poll(() => order(page)).toEqual(["SRC-P1", "SRC-P2", "SRC-P3"]);

  await page.locator('[data-feature="SRC-P3"]').dragTo(page.locator('[data-feature="SRC-P1"]'));
  await expect.poll(() => order(page)).toEqual(["SRC-P3", "SRC-P1", "SRC-P2"]);

  await menu("SRC-P1", "pause");
  await expect(page.locator('[data-feature="SRC-P1"]').getByTestId("features-paused")).toBeVisible();
  expect(writes.some((w) => w.attributes?.owner_paused === true)).toBe(true);

  await page.getByTestId("features-priority-log").locator("summary").click();
  expect(await page.getByTestId("features-priority-log-item").count()).toBeGreaterThan(4);

  await page.getByTestId("delivery-tab-board").click();
  const cards = page.getByTestId("delivery-lane-coding").getByTestId("delivery-row");
  await expect(cards.first()).toContainText("SRC-P3");
  await expect(cards.first().getByTestId("delivery-priority")).toHaveCount(0);
  await page.screenshot({ path: "test-results/owner_priority-board.png" });
});

/** @implements WID-143 — AC-3: the lane order equals the dispatch order; Raise in the right panel moves the card. */
test("owner_priority_board: Raise in the right panel moves the card and the lane keeps the dispatch order @delivery-card-priority-panel", async ({ page }) => {
  const consoleErrors = watchConsole(page);
  const { writes, dispatch } = await stub(page);
  await openView(page, "board");
  await page.getByTestId("delivery-tab-board").click();
  await expect.poll(() => cardOrder(page)).toEqual(["SRC-P1", "SRC-P2", "SRC-P3"]);
  expect(await cardOrder(page)).toEqual(dispatch());

  const p3 = page.getByTestId("delivery-lane-coding").getByTestId("delivery-row").filter({ hasText: "SRC-P3" });
  await p3.getByTestId("element-link").first().click();
  const panel = page.locator(".panel-right").getByTestId("card-priority-panel");
  await panel.getByTestId("card-priority-raise").click();
  await expect.poll(() => cardOrder(page)).toEqual(["SRC-P1", "SRC-P3", "SRC-P2"]);
  expect(await cardOrder(page)).toEqual(dispatch());
  expect(writes.some((w) => w.id === "SRC-P3" && typeof w.attributes?.owner_rank === "number")).toBe(true);

  await expect(page.locator(ERROR_UI)).toHaveCount(0);
  await step(page, null, "owner_priority_board");
  expect(consoleErrors, "no console errors").toEqual([]);
});

/** @implements WID-143 — AC-4: Features drag and row menu, every change with a notice whose Undo restores the order. */
test("owner_priority_features: drag and row menu To top, Raise, Lower and Pause, each with Undo", async ({ page }) => {
  const consoleErrors = watchConsole(page);
  await stub(page);
  await openView(page, "board");
  await page.getByTestId("delivery-tab-features").click();
  await expect(page.getByTestId("features-table")).toBeVisible();
  const start = ["SRC-P1", "SRC-P2", "SRC-P3"];
  await expect.poll(() => order(page)).toEqual(start);

  const undo = async () => {
    await expect(page.getByTestId("features-priority-notice")).toBeVisible();
    await page.getByTestId("features-undo").click();
    await expect(page.getByTestId("features-priority-notice")).toHaveCount(0);
    await expect.poll(() => order(page)).toEqual(start);
  };

  await page.locator('[data-feature="SRC-P3"]').dragTo(page.locator('[data-feature="SRC-P1"]'));
  await expect.poll(() => order(page)).toEqual(["SRC-P3", "SRC-P1", "SRC-P2"]);
  await undo();

  await rowMenu(page, "SRC-P3", "top");
  await expect.poll(() => order(page)).toEqual(["SRC-P3", "SRC-P1", "SRC-P2"]);
  await undo();

  await rowMenu(page, "SRC-P2", "raise");
  await expect.poll(() => order(page)).toEqual(["SRC-P2", "SRC-P1", "SRC-P3"]);
  await undo();

  await rowMenu(page, "SRC-P2", "lower");
  await expect.poll(() => order(page)).toEqual(["SRC-P1", "SRC-P3", "SRC-P2"]);
  await undo();

  await rowMenu(page, "SRC-P1", "pause");
  await expect(page.locator('[data-feature="SRC-P1"]').getByTestId("features-paused")).toBeVisible();
  await step(page, null, "owner_priority_features-paused");
  await undo();
  await expect(page.locator('[data-feature="SRC-P1"]').getByTestId("features-paused")).toHaveCount(0);

  await expect(page.locator(ERROR_UI)).toHaveCount(0);
  await step(page, null, "owner_priority_features");
  expect(consoleErrors, "no console errors").toEqual([]);
});

/** @implements WID-143 — AC-7: a Board card contains only its id, title and lane state. */
test("WID-143 AC-7: Board card shows only id, title and lane state @delivery-plain-card", async ({ page }) => {
  const consoleErrors = watchConsole(page);
  await stub(page);
  await openView(page, "board");
  await page.getByTestId("delivery-tab-board").click();
  const card = page.getByTestId("delivery-lane-coding").getByTestId("delivery-row").filter({ hasText: "SRC-P2" });
  await page.mouse.move(0, 0);
  await expect(card).toHaveAttribute("data-spec-id", "WID-143");
  await expect(card.getByTestId("element-link")).toHaveText(["SRC-P2"]);
  await expect(card.locator(".card-title")).toHaveText("Title SRC-P2");
  await expect(card.getByTestId("delivery-lane-state")).toHaveText("Waiting");
  await expect(card).toHaveText(/^SRC-P2\s*Title SRC-P2\s*Waiting$/);
  await expect(card).not.toContainText(/rank|queue|attempt|waits[ -]for|COM-W1|Raise|Lower|Path/i);
  await expect(card.locator("a, details, progress")).toHaveCount(0);
  await expect(card.getByRole("button")).toHaveCount(1);
  await card.hover();
  await expect(card.getByTestId("delivery-where-now")).toHaveText("Waiting");
  await expect(card).not.toContainText("COM-W1");
  await expect(page.locator(ERROR_UI)).toHaveCount(0);
  await step(page, null, "delivery-plain-card");
  expect(consoleErrors, "no console errors").toEqual([]);
});

/** @implements WID-143 @implements CON-202 — AC-5: the card is plain; the right panel shows priority, queue, waits-for, Raise and Lower. */
test("owner_priority_card_details: plain card; priority facts, Raise and Lower in the right panel @delivery-plain-card @delivery-card-priority-panel", async ({ page }) => {
  const consoleErrors = watchConsole(page);
  await stub(page);
  await openView(page, "board");
  await page.getByTestId("delivery-tab-board").click();
  await expect.poll(() => cardOrder(page)).toEqual(["SRC-P1", "SRC-P2", "SRC-P3"]);

  const card = (id: string) => page.getByTestId("delivery-lane-coding").getByTestId("delivery-row").filter({ hasText: id });
  const p2 = card("SRC-P2");
  await expect(p2).toContainText("Title SRC-P2");
  for (const t of ["delivery-priority", "delivery-priority-rank", "delivery-priority-queue", "delivery-priority-attempt", "delivery-priority-waits", "delivery-priority-raise", "delivery-priority-lower", "delivery-priority-path"]) {
    await expect(p2.getByTestId(t)).toHaveCount(0);
  }
  await expect(page.locator('[data-spec-id="WID-089"]')).toHaveCount(0);

  await p2.getByTestId("element-link").first().click();
  const panel = page.locator(".panel-right").getByTestId("card-priority-panel");
  await expect(panel).toHaveAttribute("data-spec-id", "CON-202");
  await expect(panel.getByTestId("card-priority-number")).toHaveText("priority 1");
  await expect(panel.getByTestId("card-priority-queue")).toHaveText("queue position 2");
  await expect(panel.getByTestId("card-priority-waits")).toHaveText("waits for COM-W1");
  await expect(panel.getByRole("button", { name: "Raise", exact: true })).toBeVisible();
  await expect(panel.getByRole("button", { name: "Lower", exact: true })).toBeVisible();
  await expect(panel.getByRole("list", { name: "Priority log" })).toBeAttached();
  await step(page, null, "owner_priority_card_details");

  await panel.getByTestId("card-priority-lower").click();
  await expect.poll(() => cardOrder(page)).toEqual(["SRC-P1", "SRC-P3", "SRC-P2"]);
  await expect(panel.getByTestId("card-priority-queue")).toHaveText("queue position 3");
  await expect(panel.getByTestId("card-priority-log")).toContainText("SRC-P2: rank 1 → 0");

  await expect(page.locator(ERROR_UI)).toHaveCount(0);
  await step(page, null, "owner_priority_card_details-panel");
  expect(consoleErrors, "no console errors").toEqual([]);
});

/** @implements CON-202 — AC-1: an unranked card uses derived priority; Lower updates its lane and priority log. */
test("CON-202: selected unranked Board card shows derived priority facts and Lower moves it down @delivery-card-priority-panel", async ({ page }) => {
  const consoleErrors = watchConsole(page);
  const { writes, dispatch } = await stub(page, false);
  await openView(page, "board");
  await page.getByTestId("delivery-tab-board").click();
  await expect.poll(() => cardOrder(page)).toEqual(["SRC-P1", "SRC-P2", "SRC-P3"]);

  const card = page.getByTestId("delivery-lane-coding").getByTestId("delivery-row").filter({ hasText: "SRC-P2" });
  await expect(page.getByTestId("card-priority-panel")).toHaveCount(0);
  await page.mouse.move(0, 0);
  await expect(card).toHaveText(/^SRC-P2\s*Title SRC-P2\s*Waiting$/);
  await expect(card).not.toContainText(/priority|queue|waits for|COM-W1|Raise|Lower/i);
  await card.locator(".card-title").click();
  await page.mouse.move(0, 0);

  const panel = page.locator(".panel-right").getByTestId("card-priority-panel");
  await expect(card).toHaveAttribute("aria-current", "true");
  await expect(page.locator('.panel-right [data-view-card-state="ready"]')).toBeVisible();
  await expect(panel).toBeVisible();
  await expect(panel).toHaveAttribute("data-spec-id", "CON-202");
  await expect(panel.getByTestId("card-priority-number")).toHaveText("priority 29");
  await expect(panel.getByTestId("card-priority-queue")).toHaveText("queue position 2");
  await expect(panel.getByTestId("card-priority-waits")).toHaveText("waits for COM-W1");
  await expect(panel.getByRole("button", { name: "Raise", exact: true })).toBeVisible();
  await expect(panel.getByRole("button", { name: "Lower", exact: true })).toBeVisible();
  const log = panel.getByRole("list", { name: "Priority log" });
  await expect(log).toBeAttached();
  await expect(log.locator("li")).toHaveCount(0);
  await step(page, null, "delivery-card-priority-panel-derived");

  await panel.getByRole("button", { name: "Lower", exact: true }).click();
  await expect.poll(() => cardOrder(page)).toEqual(["SRC-P1", "SRC-P3", "SRC-P2"]);
  expect(await cardOrder(page)).toEqual(dispatch());
  expect(writes).toEqual(expect.arrayContaining([
    expect.objectContaining({ id: "SRC-P2", attributes: expect.objectContaining({ owner_rank: 0 }) }),
  ]));
  await expect(panel.getByTestId("card-priority-number")).toHaveText("priority 0");
  await expect(panel.getByTestId("card-priority-queue")).toHaveText("queue position 3");
  await expect(log).toContainText("SRC-P2: rank — → 0");
  await expect(card.getByTestId("card-priority-panel")).toHaveCount(0);
  await expect(card).not.toContainText(/priority|queue|waits for|COM-W1|Raise|Lower/i);
  await expect(panel.getByRole("alert")).toHaveCount(0);
  await expect(page.locator(ERROR_UI)).toHaveCount(0);
  await step(page, null, "delivery-card-priority-panel-lowered");
  expect(consoleErrors, "no console errors").toEqual([]);
});

/**
 * @implements CON-204 — @owner-priority-notice: the owner drags one Features row, the notice is one line naming
 * only the moved item, its position and followers with Undo; Undo restores the order.
 */
test("owner_priority_notice: drag one Features row, one-line notice with Undo, press Undo @owner-priority-notice", async ({ page }) => {
  const consoleErrors = watchConsole(page);
  await stub(page);
  await openView(page, "board");
  await page.getByTestId("delivery-tab-features").click();
  await expect(page.getByTestId("features-table")).toBeVisible();
  const start = ["SRC-P1", "SRC-P2", "SRC-P3"];
  await expect.poll(() => order(page)).toEqual(start);

  await page.locator('[data-feature="SRC-P3"]').dragTo(page.locator('[data-feature="SRC-P1"]'));
  await expect.poll(() => order(page)).toEqual(["SRC-P3", "SRC-P1", "SRC-P2"]);

  const notice = page.getByTestId("features-priority-notice");
  await expect(notice).toBeVisible();
  await expect(notice).toHaveText("SRC-P3 moved to #1 · its 2 elements follow · Undo");
  for (const id of ["SRC-P1", "SRC-P2"]) await expect(notice).not.toContainText(id);
  const line = await notice.evaluate((el) => {
    const range = document.createRange();
    range.selectNodeContents(el.firstChild!);
    const rects = [...range.getClientRects()];
    const undo = el.querySelector("button")!.getBoundingClientRect();
    return { lines: rects.length, undoSharesLine: rects.length === 1 && undo.top < rects[0].bottom && undo.bottom > rects[0].top };
  });
  expect(line).toEqual({ lines: 1, undoSharesLine: true });
  await page.getByTestId("features-priority-log").locator("summary").click();
  for (const id of start) await expect(page.getByTestId("features-priority-log")).toContainText(id);
  await expect(page.locator(ERROR_UI)).toHaveCount(0);
  await step(page, null, "owner_priority_notice");

  await page.getByTestId("features-undo").click();
  await expect(notice).toHaveCount(0);
  await expect.poll(() => order(page)).toEqual(start);

  await expect(page.locator(ERROR_UI)).toHaveCount(0);
  await step(page, null, "owner_priority_notice-undo");
  expect(consoleErrors, "no console errors").toEqual([]);
});

/** @implements CON-205 @implements WID-115 */
test("acceptance row wraps at 280 in the Delivery inspector @acceptance-row-wrap", async ({ page }) => {
  const consoleErrors = watchConsole(page);
  await stub(page);
  const expected = "The criterion expectation remains readable in a narrow inspector and wraps into complete lines beside its identity and result";
  await page.route("**/mcp", async (route) => {
    const body = route.request().postDataJSON();
    const name = body?.params?.name;
    if (name !== "load_card" && name !== "code_bindings") return route.fallback();
    const payload = name === "code_bindings" ? { bindings: [] } : {
      available: true, title: "Inspector wrapping", aspect: "sources", element_type: "source", attributes: {},
      acceptance: [{ id: "AC-1", kind: "deterministic", expected }], relationships: {},
      own: { plan: null, tasks: [], verify: [], deploy: null },
    };
    return route.fulfill({ json: { jsonrpc: "2.0", id: body.id, result: { content: [{ type: "text", text: JSON.stringify(payload) }] } } });
  });
  await openView(page, "board");
  await page.getByTestId("delivery-tab-board").click();
  await page.getByTestId("delivery-lane-coding").getByTestId("delivery-row").filter({ hasText: "SRC-P1" }).getByTestId("element-link").first().click();
  const inspector = page.locator('.panel-right [data-element-card="inspector"]');
  await expect(inspector.getByTestId("design-ac-expected")).toHaveText(expected);
  const panel = page.locator(".panel-right");
  for (const width of [280, 360]) {
    await panel.evaluate((el, width) => Object.assign((el as HTMLElement).style, {
      width: `${width}px`, minWidth: `${width}px`, maxWidth: `${width}px`, flex: `0 0 ${width}px`,
    }), width);
    expect(Math.round((await panel.boundingBox())!.width)).toBe(width);
    const layout = await inspector.getByTestId("design-ac-row").evaluate((el) => {
      const text = el.querySelector('[data-testid="design-ac-expected"]')!;
      const range = document.createRange();
      range.selectNodeContents(text);
      const lines = [...range.getClientRects()];
      const bounds = el.getBoundingClientRect();
      const metadata = ["design-ac-id", "design-ac-kind", "design-ac-result"].map((id) => el.querySelector(`[data-testid="${id}"]`)!.getBoundingClientRect());
      return {
        textWidth: text.getBoundingClientRect().width,
        lines: lines.length,
        widestLine: Math.max(...lines.map((line) => line.width)),
        fits: lines.concat(metadata).every((rect) => rect.left >= bounds.left - 1 && rect.right <= bounds.right + 1),
      };
    });
    expect(layout.textWidth).toBeGreaterThan(60);
    expect(layout.lines).toBeGreaterThan(1);
    expect(layout.widestLine).toBeGreaterThan(50);
    expect(layout.fits).toBe(true);
    await step(page, null, `acceptance-row-wrap-${width}`);
  }
  await expect(page.locator(ERROR_UI)).toHaveCount(0);
  expect(consoleErrors, "no console errors").toEqual([]);
});
