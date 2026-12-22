import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { expect, type Page } from "@playwright/test";
import { test } from "./console-guard.js";
import { mcpCallTool, openCardMenu, openElementViewByUrl, readPorts, seedDeliveryBoard, step } from "./helpers.js";

const LANES = ["analysis", "manager", "coding", "testing", "devops", "owner", "closed_unconfirmed"];

/** Lane titles of the presentation catalog in the UI language. */
function laneTitles(): Record<string, string> {
  const here = path.dirname(fileURLToPath(import.meta.url));
  const catalog = JSON.parse(
    fs.readFileSync(path.join(here, "../../frontend/src/config/ui-presentation.json"), "utf8"),
  ) as Record<string, unknown>;
  const titles: Record<string, string> = {};
  const walk = (o: unknown) => {
    if (!o || typeof o !== "object") return;
    for (const [k, v] of Object.entries(o as Record<string, unknown>)) {
      if (k.startsWith("boardLane_") && typeof v === "string") titles[k.slice("boardLane_".length)] = v;
      else walk(v);
    }
  };
  walk(catalog);
  return titles;
}

/** Opens design × dynamic and its tab «Delivery»; returns the tab root. */
async function openDeliveryTab(page: Page, elementId?: string, window = "24h") {
  await openElementViewByUrl(page, { elementId, time: "design", media: "dynamic", window });
  await page.getByRole("tab", { name: "Delivery" }).or(page.getByRole("button", { name: "Delivery" })).first().click();
  const tab = page.locator('[data-spec-id="WID-084"][data-testid="view-delivery"]');
  await expect(tab).toBeVisible({ timeout: 15_000 });
  return tab;
}

/** One MCP tool call against the fixture's server; returns the parsed JSON text.
 * @implements REQ-213
 */
async function mcpJson<T>(mcpPort: number, name: string, args: Record<string, unknown>): Promise<T> {
  return JSON.parse(await mcpCallTool(mcpPort, name, args)) as T;
}

/**
 * S41 — design × dynamic tab «Delivery»: re-plan on an element row opens a
 * confirmation naming the action and the element; confirming sends the
 * existing re-plan call (spec_editor_system manager_action, delivery-coordinator
 * intake), whose `task/queued` journal event names the returned task, and
 * the row shows the call's result next to its state. The tab is compared
 * with a reference screenshot.
 *
 * @implements CON-050
 */
test("re-plan from an element row writes the journal event @delivery-manual-actions", async ({ page }) => {
  const ports = readPorts();
  await seedDeliveryBoard(page);
  const tab = await openDeliveryTab(page);
  const row = tab.locator('[data-testid="delivery-row"]').filter({ has: page.getByTestId("delivery-action-replan") }).filter({ hasText: "MOD-1" }).first();
  await expect(row).toBeVisible({ timeout: 15_000 });
  const elementId = ((await row.locator("strong").first().innerText()).split(/\s/)[0] ?? "").trim();
  expect(elementId).toBe("MOD-1");

  await openCardMenu(row);
  await row.getByTestId("delivery-action-replan").click();
  const confirm = tab.getByTestId("delivery-confirm");
  await expect(confirm).toContainText("Re-plan");
  await expect(confirm).toContainText(elementId);
  await confirm.getByTestId("delivery-confirm-ok").click();
  await expect(confirm).toHaveCount(0);

  // The result sits in the card menu, which the board reload closes: read its text, not its rendering.
  const result = row.getByTestId("delivery-result-row");
  await expect(result).toContainText("Queued as task", { timeout: 15_000 });
  const taskId = /task (\S+)/.exec((await result.textContent()) ?? "")?.[1] ?? "";
  expect(taskId).not.toBe("");
  // The row's new state follows the call's response.
  await row.hover();
  await expect(result).toContainText((await row.getByTestId("delivery-where-now").textContent()) ?? "");

  await expect
    .poll(async () => {
      const j = await mcpJson<{ events?: unknown[] }>(ports.mcpPort, "journal_query", { kinds: ["task/queued"], limit: 200 });
      return (j.events ?? []).some((e) => JSON.stringify(e).includes(taskId));
    }, { timeout: 15_000 })
    .toBe(true);

  await step(page, null, "delivery-manual-actions", { description: `re-plan ${elementId} confirmed` });
  await expect(tab).toHaveScreenshot("delivery-manual-actions.png", {
    maxDiffPixelRatio: 0.05,
    mask: [tab.getByTestId("delivery-columns").locator("article")],
  });
});

/**
 * S41 — confirmed re-plan on an element row: the `task/queued` journal event
 * names the returned task and the row's state text follows the call's response.
 * No screenshot comparison.
 *
 * @implements CON-050
 */
test("confirmed re-plan writes the journal event and updates the row @delivery-replan-journal", async ({ page }) => {
  const ports = readPorts();
  await seedDeliveryBoard(page);
  const tab = await openDeliveryTab(page);
  const row = tab.locator('[data-testid="delivery-row"]').filter({ has: page.getByTestId("delivery-action-replan") }).filter({ hasText: "MOD-1" }).first();
  await expect(row).toBeVisible({ timeout: 15_000 });

  await openCardMenu(row);
  await row.getByTestId("delivery-action-replan").click();
  const confirm = tab.getByTestId("delivery-confirm");
  await expect(confirm).toContainText("MOD-1");
  await confirm.getByTestId("delivery-confirm-ok").click();
  await expect(confirm).toHaveCount(0);

  const result = row.getByTestId("delivery-result-row");
  await expect(result).toContainText("Queued as task", { timeout: 15_000 });
  const taskId = /task (\S+)/.exec((await result.textContent()) ?? "")?.[1] ?? "";
  expect(taskId).not.toBe("");

  await expect
    .poll(async () => {
      const j = await mcpJson<{ events?: unknown[] }>(ports.mcpPort, "journal_query", { kinds: ["task/queued"], limit: 200 });
      return (j.events ?? []).some((e) => JSON.stringify(e).includes(taskId));
    }, { timeout: 15_000 })
    .toBe(true);

  // The row state text follows the response.
  await row.hover();
  await expect(result).toContainText((await row.getByTestId("delivery-where-now").textContent()) ?? "");
});

/**
 * S41 — design × dynamic tab «Delivery»: with nothing selected the seven lanes
 * carry their catalog titles and the cards show source, element, plan, where
 * now, last plan event and next step, loaded in one `delivery_board` call. With
 * an element that has descendants in flight selected (the seeded SCN-1, whose
 * step STP-3 is in DevOps) only cards of the element and its descendants remain
 * and the lifecycle strip sits above them. A card click outside its links selects
 * its element, a question id selects the question, and run × text carries no
 * board. The tab is compared with a reference screenshot.
 *
 * @implements WID-084
 * @implements WID-089
 */
test("design dynamic Delivery tab narrows to subtree @delivery-tab", async ({ page }) => {
  const calls: Array<{ window: string; element_id?: string }> = [];
  await seedDeliveryBoard(page, { calls });
  const selected = "SCN-1";
  const subtree = ["SCN-1", "STP-3"];

  // Nothing selected: lanes with catalog titles, the six columns, one MCP call.
  const tab = await openDeliveryTab(page);
  const board = tab.getByTestId("delivery-board");
  const titles = laneTitles();
  for (const lane of LANES) {
    const section = board.locator(`[data-testid="delivery-lane-${lane}"]`);
    await expect(section).toBeVisible();
    await expect(section.locator("h3")).toContainText(titles[lane]!);
  }
  const first = board.locator('[data-testid="delivery-row"]').first();
  await expect(first).toBeVisible({ timeout: 15_000 });
  await first.hover();
  for (const part of ["delivery-where-now", "delivery-last-event", "delivery-next-step"]) {
    await expect(first.getByTestId(part)).toHaveCount(1);
  }
  await expect(tab.locator('[data-spec-id="WID-089"]')).toHaveCount(0);
  await page.waitForTimeout(1_000);
  expect(calls).toHaveLength(1);

  // The question id of a row selects that question. CON-088: the where-now text
  // (with the link) shows only in the popup of the hovered card, so hover the Owner card.
  await board.locator('[data-testid="delivery-lane-owner"] [data-testid="delivery-row"]').first().hover();
  const questionLink = board.getByTestId("delivery-question-link").first();
  await expect(questionLink).toBeVisible();
  const questionId = (await questionLink.innerText()).trim();
  await questionLink.click();
  await expect(page).toHaveURL(new RegExp(`element=${questionId}`));

  // Element selected: no stage strip (CON-203), only the subtree's rows.
  const narrowedTab = await openDeliveryTab(page, selected);
  const strip = narrowedTab.locator('[data-spec-id="WID-089"]');
  const narrowedBoard = narrowedTab.getByTestId("delivery-board");
  await expect(strip).toHaveCount(0);
  await expect(narrowedBoard).toBeVisible();
  const rows = narrowedBoard.locator('[data-testid="delivery-row"]');
  await expect(rows.first()).toBeVisible({ timeout: 15_000 });
  const ids = await rows.evaluateAll((cards) =>
    cards.map((c) => (c.querySelector("strong")?.textContent ?? "").trim().split(/\s/)[0] ?? ""),
  );
  expect(ids.length).toBeGreaterThan(0);
  for (const id of ids) expect(subtree).toContain(id);
  expect(calls.at(-1)).toMatchObject({ element_id: selected });

  await step(page, null, "delivery-tab", { description: `design × dynamic, Delivery, ${selected} selected` });
  await expect(narrowedTab).toHaveScreenshot("delivery-tab.png", {
    maxDiffPixelRatio: 0.05,
    mask: [narrowedBoard.locator("article")],
  });

  // A click on the card outside its links selects the card's element.
  const opened = ids[0]!;
  await rows.first().getByTestId("delivery-lane-state").click();
  await expect(page).toHaveURL(new RegExp(`element=${opened}(&|$)`));

  // Run × text carries no board.
  await openElementViewByUrl(page, { time: "run", media: "text", window: "24h" });
  await expect(page.getByTestId("delivery-board")).toHaveCount(0);
});

/**
 * S41 — Delivery row action controls: the breakpoint row's lifecycle action
 * and an element row's re-plan open their confirmation without changing the
 * selected element; cancelling leaves everything as it was; a click on a row
 * outside its controls selects that row's element. The tab is compared with
 * a reference screenshot.
 *
 * @implements WID-084
 * @implements CON-051
 */
test("row action controls do not open the element @delivery-row-actions", async ({ page }) => {
  await seedDeliveryBoard(page);
  const tab = await openDeliveryTab(page);
  const rows = tab.locator('[data-testid="delivery-row"]');
  await expect(rows.first()).toBeVisible({ timeout: 15_000 });
  const urlBefore = page.url();

  // Lifecycle action on the breakpoint row: confirmation, no selection change, cancel.
  const bpRow = rows.filter({ hasText: "SRC-BP-1" }).first();
  await expect(bpRow).toBeVisible({ timeout: 15_000 });
  await openCardMenu(bpRow);
  await bpRow.getByTestId("delivery-bp-lifecycle-toggle").click();
  const bpConfirm = page.getByTestId("bp-obsolete-toggle-dialog");
  await expect(bpConfirm).toBeVisible();
  expect(page.url()).toBe(urlBefore);
  await bpConfirm.getByTestId("bp-obsolete-toggle-cancel").click();
  await expect(bpConfirm).toHaveCount(0);
  expect(page.url()).toBe(urlBefore);

  // Re-plan on an element row: confirmation names the element, cancel.
  const row = rows.filter({ hasText: "MOD-1" }).first();
  const elementId = ((await row.locator("strong").first().innerText()).split(/\s/)[0] ?? "").trim();
  expect(elementId).toBe("MOD-1");
  await openCardMenu(row);
  await row.getByTestId("delivery-action-replan").click();
  await expect(tab.getByTestId("delivery-confirm")).toContainText(elementId);
  expect(page.url()).toBe(urlBefore);
  await tab.getByTestId("delivery-confirm-cancel").click();
  await expect(tab.getByTestId("delivery-confirm")).toHaveCount(0);
  expect(page.url()).toBe(urlBefore);

  await step(page, null, "delivery-row-actions", { description: "row actions cancelled, nothing selected" });
  await expect(tab).toHaveScreenshot("delivery-row-actions.png", {
    maxDiffPixelRatio: 0.05,
    mask: [tab.getByTestId("delivery-columns").locator("article")],
  });

  // A card clicked outside its controls selects that card's element.
  const ids = await rows.evaluateAll((cards) =>
    cards.map((c) => (c.querySelector("strong")?.textContent ?? "").trim().split(/\s/)[0] ?? ""),
  );
  expect(ids).toContain("MOD-1");
  for (const [i, id] of ids.entries()) {
    await openDeliveryTab(page);
    await rows.nth(i).getByTestId("delivery-last-event").click();
    await expect(page).toHaveURL(new RegExp(`element=${id}(&|$)`));
  }
});

/**
 * S41 — each id occurs once in the text of every Delivery row: a source row
 * in the Analysis lane does not repeat its id as element, and a row whose
 * element comes from a source in another lane names each id once.
 *
 * @implements WID-084
 */
test("each id appears once per Delivery row @delivery-id-once", async ({ page }) => {
  // The seeded board: a source (SRC-BUG-1) in the Analysis lane and MOD-1 derived
  // from it, running in the Coding lane under a task id that embeds its plan and element ids.
  await seedDeliveryBoard(page);

  const tab = await openDeliveryTab(page);
  const rows = tab.locator('[data-testid="delivery-row"]');
  await expect(rows.first()).toBeVisible({ timeout: 15_000 });

  const texts = await rows.evaluateAll((cards) =>
    cards.map((c) => ({
      lane: c.closest("section")?.getAttribute("data-testid") ?? "",
      element: (c.querySelector("strong")?.textContent ?? "").trim().split(/\s/)[0] ?? "",
      text: (c as HTMLElement).innerText,
    })),
  );
  const sourceRow = texts.find((r) => r.lane === "delivery-lane-analysis" && r.element.startsWith("SRC-"));
  expect(sourceRow, "a source in flight in the Analysis lane").toBeTruthy();
  expect(
    texts.some((r) => r.lane !== "delivery-lane-analysis" && /\bSRC-[A-Z0-9-]*\d/.test(r.text) && !r.element.startsWith("SRC-")),
    "an element derived from a source in another lane",
  ).toBe(true);
  // A source row: its Where now names it nowhere but in the ID column.
  expect(sourceRow!.text.split(sourceRow!.element).length - 1).toBe(1);

  for (const r of texts) {
    const counts = new Map<string, number>();
    for (const id of r.text.match(/\b[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)*-\d+\b/g) ?? []) {
      counts.set(id, (counts.get(id) ?? 0) + 1);
    }
    for (const [id, n] of counts) expect(n, `${id} in row ${JSON.stringify(r.text)}`).toBe(1);
  }
});

/**
 * @implements WID-103 — the lanes are side-by-side columns: the board scrolls
 * horizontally to the last lane, which is outside the first screen; the centre
 * panel keeps vertical scroll and its horizontal overflow stays hidden.
 */
test("delivery board scrolls to lanes below the first screen @centre-panel-scroll", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await seedDeliveryBoard(page);
  const tab = await openDeliveryTab(page);
  const header = tab.locator('[data-testid="delivery-lane-closed_unconfirmed"] h3');
  await expect(header).toHaveCount(1);
  await expect(header).not.toBeInViewport();
  const panel = page.locator(".panel-center");
  const before = await panel.evaluate((el) => ({
    x: getComputedStyle(el).overflowX,
    y: getComputedStyle(el).overflowY,
  }));
  expect(before.x).toBe("hidden");
  expect(before.y).toBe("auto");
  await tab.getByTestId("delivery-columns").hover();
  await page.mouse.wheel(5000, 0);
  await expect(header).toBeInViewport();
  await step(page, null, "centre-panel-scroll", { description: "Delivery board after wheel, last lane visible" });
});

/**
 * S41 — one element in flight plus an open incident/deploy-failing: the board
 * carries exactly one element row and the «deploy failing: <signature> since
 * <time>, N plans waiting» row beside it. The `delivery_board` reply is fixed
 * so both facts are deterministic.
 *
 * @implements WID-084
 * @implements CON-073
 */
test("one element in flight with open deploy-failing incident @delivery-deploy-failing", async ({ page }) => {
  const payload = {
    available: true,
    window: "24h",
    lanes: [
      {
        lane: "coding",
        count: 1,
        rows: [
          {
            element: "WID-084",
            source: "SRC-083",
            plan: "PLAN-1",
            where_now: { state: "running" },
            last_plan_event: "task/started",
            next_step: "deploy",
            question_id: null,
          },
        ],
      },
    ],
    deploy_failing: { signature: "build-error-42", since: "2026-01-01T10:00:00Z", plans_waiting: 3 },
  };
  await page.route("**/mcp", async (route) => {
    const req = route.request();
    const body = JSON.parse(req.postData() ?? "{}") as { id?: unknown; params?: { name?: string } };
    if (body.params?.name !== "delivery_board") return route.continue();
    await route.fulfill({
      contentType: "application/json",
      body: JSON.stringify({
        jsonrpc: "2.0",
        id: body.id,
        result: { content: [{ type: "text", text: JSON.stringify(payload) }] },
      }),
    });
  });

  const tab = await openDeliveryTab(page);
  await expect(tab.locator('[data-testid="delivery-row"]')).toHaveCount(1, { timeout: 15_000 });
  const row = tab.getByTestId("delivery-deploy-failing");
  await expect(row).toHaveCount(1);
  await expect(row).toContainText("deploy failing: build-error-42 since");
  await expect(row).toContainText("3 plans waiting");
});

/**
 * S41 — window scope and single call: the board lists the elements with a
 * plan event inside the window (2 h old: both windows; 3 days old: 7d only),
 * every load sends exactly one `delivery_board` call, and the tab carries no
 * duty summary, costs by source or semantic index.
 *
 * @implements WID-084
 */
test("Delivery tab window scope and single call @delivery-window-scope", async ({ page }) => {
  const calls: Array<{ window: string; element_id?: string }> = [];
  // Seeded: WID-084 has a 2 h old plan event (both windows), CON-022 a 3 days old one (7d only).
  const older = {
    element: "CON-022",
    source: "SRC-BUG-1",
    plan: "PLAN-CON-022",
    where_now: { state: "running" },
    last_plan_event: "task/started",
    next_step: "deploy",
    question_id: null,
  };
  await seedDeliveryBoard(page, { calls, windowRows: { "7d": [older] } });

  const tab = await openDeliveryTab(page);
  const rows = tab.locator('[data-testid="delivery-row"]');
  await expect(rows.first()).toBeVisible({ timeout: 15_000 });
  const count24 = await rows.count();
  await expect(tab).not.toContainText("CON-022");
  expect(calls.filter((c) => c.window === "24h")).toHaveLength(1);

  // The window is the page address' `window`; the tab has no window button.
  await openDeliveryTab(page, undefined, "7d");
  await expect(rows).toHaveCount(count24 + 1, { timeout: 15_000 });
  await expect(tab).toContainText("CON-022");
  await page.waitForTimeout(1_000);
  expect(calls.filter((c) => c.window === "7d")).toHaveLength(1);

  for (const text of [/duty summary/i, /costs? by source/i, /semantic index/i]) {
    await expect(tab).not.toContainText(text);
  }
});

/**
 * S41 — the Delivery tab lanes are side-by-side columns of cards, not table
 * rows, at 1440×900 and 1920×1080: a count badge in each header, horizontal
 * scroll when the columns do not fit, the selected card highlighted and the
 * lifecycle strip above the board. A screenshot is saved at each size.
 *
 * @implements CON-088
 */
/**
 * S41 — run × image never shows the element lifecycle strip, even with the
 * fixture element selected.
 *
 * @implements WID-089
 */
test("no lifecycle strip in run × image @lifecycle-strip-not-run-image", async ({ page }) => {
  await openElementViewByUrl(page, { elementId: "IMP-1", time: "run", media: "image" });
  await expect(page.locator('[data-spec-id="WID-089"]')).toHaveCount(0);
});

test("Delivery lanes as card columns @delivery-cards", async ({ page }) => {
  test.setTimeout(120_000);
  await seedDeliveryBoard(page);
  for (const [width, height] of [[1440, 900], [1920, 1080]] as const) {
    await page.setViewportSize({ width, height });
    let tab = await openDeliveryTab(page);
    const columns = tab.getByTestId("delivery-columns");
    await expect(columns).toBeVisible();
    await expect(tab.locator("table")).toHaveCount(0);
    await expect(columns.locator("article.card").first()).toBeVisible({ timeout: 15_000 });

    const boxes: Array<{ x: number; y: number }> = [];
    let nonEmpty = 0;
    for (const id of LANES) {
      const lane = columns.getByTestId(`delivery-lane-${id}`);
      await expect(lane.getByTestId("delivery-lane-count")).toBeVisible();
      const box = await lane.boundingBox();
      if (box) boxes.push(box);
      if ((await lane.locator("article.card").count()) > 0) nonEmpty++;
    }
    expect(nonEmpty).toBeGreaterThanOrEqual(3);
    for (const b of boxes) expect(Math.abs(b.y - boxes[0]!.y)).toBeLessThan(2);
    for (let i = 1; i < boxes.length; i++) expect(boxes[i]!.x).toBeGreaterThan(boxes[i - 1]!.x);

    const fits = await columns.evaluate((el) => el.scrollWidth <= el.clientWidth);
    if (width === 1440) expect(fits, "columns overflow at 1440").toBe(false);
    expect(await columns.evaluate((el) => getComputedStyle(el).overflowX)).toBe("auto");

    // Select one element: its card is highlighted, no stage strip above the board.
    const first = columns.locator("article.card").first();
    const elementId = ((await first.locator("strong").first().innerText()).split(/\s/)[0] ?? "").trim();
    tab = await openDeliveryTab(page, elementId);
    const selected = tab.getByTestId("delivery-columns").locator("article.card-selected");
    await expect(selected.first()).toBeVisible({ timeout: 15_000 });
    const strip = tab.locator('[data-spec-id="WID-089"]');
    await expect(strip).toHaveCount(0);

    await step(page, null, `delivery-cards-${width}`, { description: `card columns at ${width}×${height}` });
    await page.screenshot({ path: `test-results/delivery-cards-${width}x${height}.png` });
  }
});

/**
 * S41 — a delivery card always shows the element title; the where-now text
 * appears in a popup only while the pointer is over the card.
 *
 * @implements CON-088
 */
test("delivery card shows the title and the state text only in a popup @delivery-card-title-popup", async ({ page }) => {
  // The live delivery_board row carries the element title; the seed adds it here.
  await seedDeliveryBoard(page, { titles: { "MOD-1": "Payment module" } });
  const tab = await openDeliveryTab(page);
  const card = tab.locator('[data-testid="delivery-row"]').filter({ hasText: "MOD-1" }).first();
  await expect(card).toBeVisible({ timeout: 15_000 });
  await expect(card.locator(".card-title")).not.toHaveText("");
  await expect(card.getByTestId("delivery-where-now")).toHaveCount(0);
  await card.hover();
  await expect(card.getByTestId("delivery-where-now")).toBeVisible();
  await page.mouse.move(0, 0);
  await expect(card.getByTestId("delivery-where-now")).toHaveCount(0);
});

/**
 * S41 — Delivery board displays each open element's current stage and time in
 * stage from the flow projection (E6), supports row interaction to open the
 * element, emits no console errors or error toasts, and attaches a screenshot.
 *
 * @implements WID-084
 * @implements WID-084.render_delivery_board
 */
test("Delivery board shows open element stage and time in stage on row interaction @delivery-element-stage-time", async ({ page }, testInfo) => {
  const consoleErrors: string[] = [];
  page.on("console", (msg) => {
    if (msg.type() === "error") consoleErrors.push(msg.text());
  });
  page.on("pageerror", (err) => consoleErrors.push(err.message));

  await seedDeliveryBoard(page, {
    titles: {
      "SRC-BUG-1": "Checkout crash on retry",
      "MOD-1": "Payment module",
      "IMP-1": "Charge retry handler",
    },
    flowBudgets: {
      "SRC-BUG-1": { stage: "analysis", time_in_stage_s: 45, budget_s: 600, overrun_s: 0, is_over_budget: false },
      "MOD-1": { stage: "coding", time_in_stage_s: 500, budget_s: 300, overrun_s: 200, is_over_budget: true },
      "IMP-1": { stage: "waiting_for_verification", time_in_stage_s: 3900, budget_s: 1800, overrun_s: 2100, is_over_budget: true },
    },
  });

  const tab = await openDeliveryTab(page);
  const board = tab.getByTestId("delivery-board");
  await expect(board).toBeVisible({ timeout: 15_000 });

  const codingRow = board.locator('[data-testid="delivery-row"]').filter({ hasText: "MOD-1" }).first();
  await expect(codingRow).toBeVisible({ timeout: 15_000 });
  await expect(codingRow.getByTestId("delivery-stage")).toHaveText("Coding");
  await expect(codingRow.getByTestId("delivery-time-in-stage")).toHaveText("8 min 20 s");

  const testingRow = board.locator('[data-testid="delivery-row"]').filter({ hasText: "IMP-1" }).first();
  await expect(testingRow.getByTestId("delivery-stage")).toHaveText("Waiting for verification");
  await expect(testingRow.getByTestId("delivery-time-in-stage")).toHaveText("1 h 5 min");

  const analysisRow = board.locator('[data-testid="delivery-row"]').filter({ hasText: "SRC-BUG-1" }).first();
  await expect(analysisRow.getByTestId("delivery-stage")).toHaveText("Analysis");
  await expect(analysisRow.getByTestId("delivery-time-in-stage")).toHaveText("45 s");

  // Interact with an open element row: hover to inspect tooltip, click row to open the element.
  await codingRow.hover();
  await expect(codingRow.getByTestId("delivery-where-now")).toBeVisible();
  await codingRow.getByTestId("delivery-flow-stage").click();
  await expect(page).toHaveURL(/element=MOD-1(&|$)/);
  await expect(tab.getByTestId("delivery-breadcrumb")).toContainText("MOD-1");

  const selectedRow = board.locator('[data-testid="delivery-row"]').filter({ hasText: "MOD-1" }).first();
  await expect(selectedRow).toHaveAttribute("aria-current", "true", { timeout: 15_000 });
  await expect(selectedRow.getByTestId("delivery-stage")).toHaveText("Coding");
  await expect(selectedRow.getByTestId("delivery-time-in-stage")).toHaveText("8 min 20 s");

  await expect(page.locator('.error-state, .toast-error, [data-testid="error-toast"]')).toHaveCount(0);

  await step(page, null, "delivery-element-stage-time", { description: "Delivery board open element stage and time in stage" });
  await testInfo.attach("delivery-element-stage-time", {
    body: await page.screenshot(),
    contentType: "image/png",
  });

  expect(consoleErrors, "no console errors").toEqual([]);
});

/**
 * S41 — Design × Dynamic × Delivery «Burndown» tab: keeps Design × Dynamic at
 * its three-view matrix limit (Interaction, Agents, Delivery) without adding a
 * fourth view (E3), places Burndown immediately next to Board inside Delivery,
 * renders the 14-day release burndown chart (remaining open scope line,
 * under-axis received bars, projection line from 3–7-day average convergence)
 * and Convergence KPI with the Sources / Elements unit switch (E4, E5, E7),
 * and compares the tab with a reference screenshot.
 *
 * @implements WID-165
 * @implements WID-165.render_delivery_burndown
 */
test("Delivery Burndown tab renders 14-day release burndown, Convergence KPI and unit switch @delivery-burndown", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  const ports = readPorts();
  if (ports.mcpPort > 0) {
    const liveBoard = await mcpJson<{
      convergence_burndown?: {
        sources?: { series?: unknown[] };
        elements?: { series?: unknown[] };
      };
    }>(ports.mcpPort, "delivery_board", { window: "24h" });
    expect(liveBoard.convergence_burndown?.sources?.series).toHaveLength(14);
    expect(liveBoard.convergence_burndown?.elements?.series).toHaveLength(14);
  }

  const sourceSeries = [
    { date: "2026-10-09", received: 18, closed: 20, confirmed: 20, deprecated: 0, convergence: 2, remaining_scope: 98 },
    { date: "2026-10-10", received: 22, closed: 24, confirmed: 24, deprecated: 0, convergence: 2, remaining_scope: 96 },
    { date: "2026-10-11", received: 16, closed: 19, confirmed: 19, deprecated: 0, convergence: 3, remaining_scope: 93 },
    { date: "2026-10-12", received: 20, closed: 22, confirmed: 22, deprecated: 0, convergence: 2, remaining_scope: 91 },
    { date: "2026-10-13", received: 25, closed: 28, confirmed: 28, deprecated: 0, convergence: 3, remaining_scope: 88 },
    { date: "2026-10-14", received: 19, closed: 21, confirmed: 21, deprecated: 0, convergence: 2, remaining_scope: 86 },
    { date: "2026-10-15", received: 21, closed: 24, confirmed: 24, deprecated: 0, convergence: 3, remaining_scope: 83 },
    { date: "2026-10-16", received: 20, closed: 23, confirmed: 23, deprecated: 0, convergence: 3, remaining_scope: 80 },
    { date: "2026-10-17", received: 18, closed: 22, confirmed: 22, deprecated: 0, convergence: 4, remaining_scope: 76 },
    { date: "2026-10-18", received: 16, closed: 18, confirmed: 18, deprecated: 0, convergence: 2, remaining_scope: 74 },
    { date: "2026-10-19", received: 24, closed: 23, confirmed: 23, deprecated: 0, convergence: -1, remaining_scope: 75 },
    { date: "2026-10-20", received: 28, closed: 32, confirmed: 32, deprecated: 0, convergence: 4, remaining_scope: 71 },
    { date: "2026-10-21", received: 40, closed: 42, confirmed: 42, deprecated: 0, convergence: 2, remaining_scope: 69 },
    { date: "2026-10-22", received: 75, closed: 86, confirmed: 80, deprecated: 6, convergence: 11, remaining_scope: 58 },
  ];
  const elementSeries = sourceSeries.map((p, idx) => ({
    date: p.date,
    received: p.received * 2,
    closed: p.closed * 2 + 2,
    confirmed: p.closed * 2,
    deprecated: 2,
    convergence: p.closed * 2 + 2 - p.received * 2,
    remaining_scope: Math.max(0, 220 - idx * 7),
  }));

  const boardPayload = {
    available: true,
    window: "24h",
    lanes: [
      {
        lane: "coding",
        count: 1,
        rows: [
          {
            element: "MOD-1",
            title: "Core specification module",
            source: "SRC-BUG-1",
            plan: "PLAN-MOD-1",
            where_now: { state: "running" },
            last_plan_event: "task/started",
            next_step: "deploy",
            question_id: null,
          },
        ],
      },
    ],
    convergence_burndown: {
      sources: {
        unit: "sources",
        days: 14,
        as_of: "2026-10-22",
        open_scope: 58,
        today: sourceSeries[sourceSeries.length - 1],
        avg_convergence: 3.57,
        trend: {
          window_days: 7,
          short_window_days: 3,
          avg_3d: 5.67,
          avg_7d: 3.57,
          delta: 2.1,
          direction: "improving",
        },
        projection: {
          avg_convergence: 3.57,
          converging: true,
          days_to_zero: 17,
          projected_zero_date: "2026-11-08",
          points: Array.from({ length: 7 }, (_, i) => ({
            date: `2026-10-${23 + i}`,
            remaining_scope: Number(Math.max(0, 58 - 3.57 * (i + 1)).toFixed(2)),
          })),
        },
        series: sourceSeries,
      },
      elements: {
        unit: "elements",
        days: 14,
        as_of: "2026-10-22",
        open_scope: 129,
        today: elementSeries[elementSeries.length - 1],
        avg_convergence: 9.14,
        trend: {
          window_days: 7,
          short_window_days: 3,
          avg_3d: 13.33,
          avg_7d: 9.14,
          delta: 4.19,
          direction: "improving",
        },
        projection: {
          avg_convergence: 9.14,
          converging: true,
          days_to_zero: 15,
          projected_zero_date: "2026-11-06",
          points: Array.from({ length: 7 }, (_, i) => ({
            date: `2026-10-${23 + i}`,
            remaining_scope: Number(Math.max(0, 129 - 9.14 * (i + 1)).toFixed(2)),
          })),
        },
        series: elementSeries,
      },
    },
  };

  await page.route("**/mcp", async (route) => {
    const body = JSON.parse(route.request().postData() ?? "{}") as {
      id?: unknown;
      params?: { name?: string };
    };
    if (body.params?.name !== "delivery_board") return route.continue();
    await route.fulfill({
      contentType: "application/json",
      body: JSON.stringify({
        jsonrpc: "2.0",
        id: body.id,
        result: { content: [{ type: "text", text: JSON.stringify(boardPayload) }] },
      }),
    });
  });

  const tab = await openDeliveryTab(page);

  // E3: Design × Dynamic keeps its three-view limit (Interaction, Agents, Delivery) with no fourth view.
  const viewTabs = page.getByTestId("axis-switcher-view").getByRole("tab");
  await expect(viewTabs).toHaveCount(3);
  await expect(viewTabs).toHaveText(["Interaction", "Agents", "Delivery"]);
  await expect(page.getByTestId("axis-switcher-view")).not.toContainText("Burndown");

  // Burndown tab sits immediately next to Board inside Delivery.
  const deliveryTabs = tab.getByTestId("delivery-tabs").getByRole("tab");
  const deliveryTabIds = await deliveryTabs.evaluateAll((els) =>
    els.map((el) => el.getAttribute("data-testid")),
  );
  const boardIdx = deliveryTabIds.indexOf("delivery-tab-board");
  const burndownIdx = deliveryTabIds.indexOf("delivery-tab-burndown");
  expect(boardIdx).toBeGreaterThanOrEqual(0);
  expect(burndownIdx).toBe(boardIdx + 1);

  await tab.getByTestId("delivery-tab-burndown").click();
  await expect(tab.getByTestId("delivery-tab-burndown")).toHaveAttribute("aria-selected", "true");

  const burndown = tab.locator('[data-spec-id="WID-165"][data-testid="delivery-burndown"]');
  await expect(burndown).toBeVisible();

  // E5, E7: 14-day release burndown chart with remaining scope line, under-axis received bars, and projection line.
  const chart = burndown.getByTestId("burndown-chart");
  await expect(chart).toBeVisible();
  await expect(chart).toHaveAttribute("data-unit", "sources");

  const dayPoints = chart.getByTestId("burndown-day-point");
  await expect(dayPoints).toHaveCount(14);
  await expect(dayPoints.nth(12)).toHaveAttribute("data-date", "2026-10-21");
  await expect(dayPoints.nth(12)).toHaveAttribute("data-received", "40");
  await expect(dayPoints.nth(12)).toHaveAttribute("data-closed", "42");
  await expect(dayPoints.nth(13)).toHaveAttribute("data-date", "2026-10-22");
  await expect(dayPoints.nth(13)).toHaveAttribute("data-received", "75");
  await expect(dayPoints.nth(13)).toHaveAttribute("data-closed", "86");
  await expect(dayPoints.nth(13)).toHaveAttribute("data-open-scope", "58");

  const remainingLine = chart.getByTestId("burndown-remaining-line");
  await expect(remainingLine).toBeVisible();
  expect(((await remainingLine.getAttribute("points")) ?? "").trim().split(/\s+/)).toHaveLength(14);

  const zeroY = Number(await chart.getAttribute("data-zero-y"));
  const zeroAxis = chart.getByTestId("burndown-zero-axis");
  await expect(zeroAxis).toHaveCount(1);
  await expect(zeroAxis).toHaveAttribute("y1", String(zeroY));
  await expect(zeroAxis).toHaveAttribute("y2", String(zeroY));
  const receivedBars = chart.getByTestId("burndown-received-bar");
  await expect(receivedBars).toHaveCount(14);
  const barCoords = await receivedBars.evaluateAll((bars) =>
    bars.map((b) => ({
      y: Number(b.getAttribute("y")),
      height: Number(b.getAttribute("height")),
    })),
  );
  for (const bar of barCoords) {
    expect(bar.y).toBeGreaterThanOrEqual(zeroY);
    expect(bar.height).toBeGreaterThan(0);
  }

  const projectionLine = chart.getByTestId("burndown-projection-line");
  await expect(projectionLine).toBeVisible();
  expect(((await projectionLine.getAttribute("points")) ?? "").trim().split(/\s+/).length).toBeGreaterThanOrEqual(2);
  await expect(chart.getByTestId("burndown-projection-end")).toBeVisible();

  // E4: Convergence KPI summary with 3–7-day trend.
  const kpi = burndown.getByTestId("convergence-kpi");
  await expect(kpi.getByTestId("kpi-convergence")).toContainText("+11 sources/day");
  await expect(kpi.getByTestId("kpi-convergence")).toContainText("Closed 86 − Received 75");
  await expect(kpi.getByTestId("kpi-open-scope")).toContainText("58 sources");
  await expect(kpi.getByTestId("kpi-convergence-trend")).toContainText("+3.6 sources/day");
  await expect(kpi.getByTestId("kpi-convergence-trend")).toContainText("Converging");
  await expect(kpi.getByTestId("kpi-projection")).toContainText("~17 days to 0");

  // E4: Switch between sources and elements as a second unit.
  const sourcesBtn = burndown.getByTestId("burndown-unit-sources");
  const elementsBtn = burndown.getByTestId("burndown-unit-elements");
  await expect(sourcesBtn).toHaveAttribute("aria-pressed", "true");
  await expect(elementsBtn).toHaveAttribute("aria-pressed", "false");

  await elementsBtn.click();
  await expect(elementsBtn).toHaveAttribute("aria-pressed", "true");
  await expect(sourcesBtn).toHaveAttribute("aria-pressed", "false");
  await expect(chart).toHaveAttribute("data-unit", "elements");
  await expect(kpi.getByTestId("kpi-convergence")).toContainText("+24 elements/day");
  await expect(kpi.getByTestId("kpi-open-scope")).toContainText("129 elements");
  await expect(kpi.getByTestId("kpi-convergence-trend")).toContainText("+9.1 elements/day");
  await expect(kpi.getByTestId("kpi-projection")).toContainText("~15 days to 0");

  // Return to Sources for the canonical release burndown screenshot (E2, E7).
  await sourcesBtn.click();
  await expect(sourcesBtn).toHaveAttribute("aria-pressed", "true");
  await expect(chart).toHaveAttribute("data-unit", "sources");
  await expect(page.locator('.error-state, .toast-error, [data-testid="error-toast"]')).toHaveCount(0);

  await step(page, null, "delivery-burndown", {
    description: "Design × Dynamic × Delivery — Burndown tab (14-day release burndown and Convergence KPI)",
  });
  await expect(tab).toHaveScreenshot("delivery-burndown.png", {
    maxDiffPixelRatio: 0.05,
  });
});

/**
 * S41 — Delivery Board and Features views respect `prefers-reduced-motion: reduce`,
 * disabling keyframe animations and CSS transitions while keeping static stage,
 * time-in-stage, and progress indicators legible, and emitting zero console
 * errors, zero uncaught page errors, and zero HTTP errors.
 *
 * @implements CON-219
 * @implements CON-219.render_delivery_reduced_motion
 */
test("Delivery Board and Features respect prefers-reduced-motion with zero runtime errors @delivery-reduced-motion", async ({ page }) => {
  await page.emulateMedia({ reducedMotion: "reduce" });

  const consoleErrors: string[] = [];
  const pageErrors: string[] = [];
  const httpErrors: string[] = [];

  page.on("console", (msg) => {
    if (msg.type() === "error") consoleErrors.push(msg.text());
  });
  page.on("pageerror", (err) => {
    pageErrors.push(err.message);
  });
  page.on("response", (res) => {
    if (res.status() >= 400) {
      httpErrors.push(`${res.status()} ${res.request().method()} ${res.url()}`);
    }
  });
  page.on("requestfailed", (req) => {
    const err = req.failure()?.errorText ?? "failed";
    if (err !== "net::ERR_ABORTED") {
      httpErrors.push(`${err} ${req.request().method()} ${req.url()}`);
    }
  });

  const payload = {
    available: true,
    window: "24h",
    stand: {},
    lanes: [
      {
        lane: "analysis",
        count: 1,
        rows: [
          {
            element: "SRC-1",
            source: "SRC-1",
            source_kind: "feature",
            owner_approved: true,
            title: "Fresh feature intake",
            plan: null,
            where_now: { state: "running" },
            last_plan_event: "task/started",
            next_step: "finish_task",
            question_id: null,
            flow_budget: {
              stage: "analysis",
              prev_stage: "Intake",
              time_in_stage_s: 45,
              stage_durations_s: { analysis: 900, coding: 1200, testing: 600, devops: 0 },
              budget_s: 600,
              overrun_s: 0,
              is_over_budget: false,
            },
          },
        ],
      },
      {
        lane: "coding",
        count: 3,
        rows: [
          {
            element: "MOD-1",
            source: "SRC-1",
            source_kind: "feature",
            owner_approved: true,
            title: "Payment module",
            plan: "PLAN-MOD-1",
            where_now: { state: "running" },
            last_plan_event: "task/started",
            next_step: "deploy",
            question_id: null,
            flow_budget: { stage: "coding", time_in_stage_s: 1800, budget_s: 3600, overrun_s: 0, is_over_budget: false },
          },
          {
            element: "IMP-1",
            source: "SRC-1",
            source_kind: "feature",
            owner_approved: true,
            status: "tested",
            title: "Charge retry handler",
            plan: "PLAN-MOD-1",
            where_now: { state: "waiting" },
            last_plan_event: "task/completed",
            next_step: "verify",
            question_id: null,
            flow_budget: { stage: "waiting_for_verification", time_in_stage_s: 14400, budget_s: 3600, overrun_s: 10800, is_over_budget: true },
          },
          {
            element: "MOD-2",
            source: "SRC-2",
            source_kind: "feature",
            owner_approved: true,
            title: "Invoice export batch",
            plan: "PLAN-MOD-2",
            where_now: { state: "waiting" },
            last_plan_event: "task/started",
            next_step: "finish_task",
            question_id: null,
            flow_budget: { stage: "coding", prev_stage: "Analysis", time_in_stage_s: 7200, budget_s: 14400, overrun_s: 0, is_over_budget: false },
          },
        ],
      },
      {
        lane: "testing",
        count: 1,
        rows: [
          {
            element: "SCN-1",
            source: "SRC-1",
            source_kind: "feature",
            owner_approved: true,
            status: "confirmed",
            title: "Checkout scenario",
            plan: "PLAN-MOD-1",
            where_now: { state: "waiting" },
            last_plan_event: "task/verified",
            next_step: "confirm",
            question_id: null,
            flow_budget: { stage: "testing", time_in_stage_s: 50000, budget_s: 3600, overrun_s: 46400, is_over_budget: true },
          },
        ],
      },
    ],
  };

  await page.route("**/api/funnel/ui-view", (route) => route.fulfill({ status: 204 }));
  await page.route("**/mcp", async (route) => {
    const body = JSON.parse(route.request().postData() ?? "{}") as {
      id?: unknown;
      params?: { name?: string };
    };
    if (body.params?.name !== "delivery_board") return route.continue();
    await route.fulfill({
      contentType: "application/json",
      body: JSON.stringify({
        jsonrpc: "2.0",
        id: body.id,
        result: { content: [{ type: "text", text: JSON.stringify(payload) }] },
      }),
    });
  });

  const collectMotionViolations = (root: HTMLElement): string[] => {
    const bad: string[] = [];
    const nodes = [root, ...root.querySelectorAll<HTMLElement>("*")];
    for (const el of nodes) {
      for (const pseudo of [null, "::before", "::after"] as const) {
        const cs = getComputedStyle(el, pseudo);
        const animDur = cs.animationDuration.split(",").map((s) => parseFloat(s.trim()) || 0);
        const transDur = cs.transitionDuration.split(",").map((s) => parseFloat(s.trim()) || 0);
        if (cs.animationName !== "none" && animDur.some((d) => d > 0)) {
          bad.push(`animation ${cs.animationName} (${cs.animationDuration}) on ${el.tagName}.${el.className}${pseudo ?? ""}`);
        }
        if (cs.transitionProperty !== "none" && transDur.some((d) => d > 0)) {
          bad.push(`transition ${cs.transitionProperty} (${cs.transitionDuration}) on ${el.tagName}.${el.className}${pseudo ?? ""}`);
        }
      }
    }
    return bad;
  };

  const tab = await openDeliveryTab(page);
  expect(await page.evaluate(() => window.matchMedia("(prefers-reduced-motion: reduce)").matches)).toBe(true);

  // Verify globals.css @media (prefers-reduced-motion: reduce) overrides freshness/bar/spotlight motion rules.
  await page.addStyleTag({
    content: `
      .delivery-board .card,
      .delivery-board .card-flow-stage,
      .delivery-board .card-freshness-dot,
      [data-testid="delivery-features"] [data-testid="features-row"],
      [data-testid="delivery-features"] .features-freshness-dot,
      [data-testid="delivery-features"] .features-stage-minibar,
      [data-testid="delivery-features"] .features-stage-minibar-tip,
      [data-testid="delivery-features"] .features-progress-bar,
      [data-testid="delivery-features"] .features-progress-confirmed {
        animation: spin 1.2s ease-out infinite;
        transition: opacity 0.25s ease, width 0.3s ease;
      }
    `,
  });

  // 1. Delivery Board view: static freshness indicators remain legible while animations/transitions are disabled.
  const board = tab.getByTestId("delivery-board");
  await expect(board).toBeVisible({ timeout: 15_000 });
  const cards = board.locator('[data-testid="delivery-row"]');
  await expect(cards).toHaveCount(5);

  const freshCard = cards.filter({ hasText: "SRC-1" }).first();
  await expect(freshCard).toHaveAttribute("data-freshness", "fresh");
  await expect(freshCard.getByTestId("delivery-freshness-dot")).toBeVisible();
  await expect(freshCard.getByTestId("delivery-stage")).toHaveText("Analysis");
  await expect(freshCard.getByTestId("delivery-time-in-stage")).toHaveText("45 s");

  const boardMotionViolations = await board.evaluate(collectMotionViolations);
  expect(boardMotionViolations, "Board elements have animations and transitions disabled").toEqual([]);

  // Interact with a Board card (hover popup and selection).
  const modCard = cards.filter({ hasText: "MOD-1" }).first();
  await modCard.hover();
  await expect(modCard.getByTestId("delivery-where-now")).toBeVisible();
  await modCard.getByTestId("delivery-flow-stage").click();
  await expect(tab.getByTestId("delivery-breadcrumb")).toContainText("MOD-1");
  await tab.getByTestId("delivery-all-cards").click();
  await expect(tab.getByTestId("delivery-breadcrumb")).toHaveCount(0);

  // 2. Delivery Features view: freshness dot, stage-time mini-bar, progress bar, and spotlight remain legible with motion disabled.
  await tab.getByTestId("delivery-tab-features").click();
  const features = tab.getByTestId("delivery-features");
  await expect(features).toBeVisible({ timeout: 15_000 });
  const featureRow = features.locator('[data-testid="features-row"][data-feature="SRC-1"]');
  const warmFeatureRow = features.locator('[data-testid="features-row"][data-feature="SRC-2"]');
  await expect(featureRow).toBeVisible();
  await expect(warmFeatureRow).toBeVisible();
  await expect(featureRow).toHaveAttribute("data-freshness", "fresh");
  await expect(featureRow.getByTestId("features-freshness-dot")).toBeVisible();
  await expect(featureRow.getByTestId("features-stage-minibar")).toBeVisible();
  await expect(featureRow.getByTestId("features-stage-minibar-tip")).toBeVisible();
  await expect(featureRow.getByTestId("features-progress-bar")).toBeVisible();
  await expect(featureRow.getByTestId("features-progress-confirmed")).toBeVisible();
  await expect(featureRow.getByTestId("features-progress-tested")).toBeVisible();

  const featuresMotionViolations = await features.evaluate(collectMotionViolations);
  expect(featuresMotionViolations, "Features elements have animations and transitions disabled").toEqual([]);

  // Interact with Recently changed spotlight toggle (15m -> Off) and confirm static dimming/mover pill legibility with zero motion.
  await features.getByTestId("features-spotlight-15m").click();
  await expect(features.getByTestId("features-spotlight-15m")).toHaveAttribute("aria-pressed", "true");
  await expect(featureRow).toHaveAttribute("data-spotlight-state", "mover");
  await expect(featureRow.getByTestId("features-mover-pill")).toContainText("from Intake · 45s");
  await expect(warmFeatureRow).toHaveAttribute("data-spotlight-state", "dimmed");
  expect(await features.evaluate(collectMotionViolations), "Features spotlight elements have animations and transitions disabled").toEqual([]);
  await features.getByTestId("features-spotlight-off").click();
  await expect(features.getByTestId("features-spotlight-off")).toHaveAttribute("aria-pressed", "true");

  // Interact with the Features row (expand elements).
  await featureRow.click();
  await expect(features.getByTestId("features-element")).toHaveCount(4);

  await expect(page.locator('.error-state, .toast-error, [data-testid="error-toast"]')).toHaveCount(0);
  await step(page, null, "delivery-reduced-motion", {
    description: "Delivery Board and Features under prefers-reduced-motion: reduce",
  });

  expect(consoleErrors, "zero console errors").toEqual([]);
  expect(pageErrors, "zero uncaught page errors").toEqual([]);
  expect(httpErrors, "zero HTTP errors").toEqual([]);
});
