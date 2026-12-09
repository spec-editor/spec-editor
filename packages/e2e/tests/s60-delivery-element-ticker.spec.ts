import { expect, type Page } from "@playwright/test";
import { test } from "./console-guard.js";
import { deleteElementCard, openElementViewByUrl, readPorts, seedDeliveryBoard, seedElementCard, step, mcpCallTool } from "./helpers.js";

/** Opens design × dynamic and its tab «Delivery»; returns the tab root. */
async function openDeliveryTab(page: Page) {
  await openElementViewByUrl(page, { time: "design", media: "dynamic", window: "24h" });
  await page.getByRole("tab", { name: "Delivery" }).or(page.getByRole("button", { name: "Delivery" })).first().click();
  const tab = page.locator('[data-spec-id="WID-084"][data-testid="view-delivery"]');
  await expect(tab).toBeVisible({ timeout: 15_000 });
  await expect(tab.locator("article.card").first()).toBeVisible({ timeout: 15_000 });
  return tab;
}

/** @implements REQ-213 — read through the fixture-scoped MCP client. */
async function elementTitle(mcpPort: number, id: string): Promise<string> {
  const element = JSON.parse(await mcpCallTool(mcpPort, "read_element", { element_id: id })) as { title?: string };
  return element.title ?? "";
}

/**
 * A click on an element id of a Delivery card opens that element's details in
 * the right panel (`.panel-right`) and keeps the Delivery view; Ctrl/Cmd+click
 * copies the id and leaves the panel as it was. The card is self-seeded: its
 * element id is the only ticker on the card; its waits-for fact lives in the
 * right panel. The ids are real model elements served through a stubbed
 * `delivery_board` answer, so the scenario needs no
 * live in-flight work. A screenshot is saved as the acceptance artefact.
 *
 * @implements WID-110
 * @implements CON-110
 * @implements CON-111
 * @implements WID-143
 * @implements CON-202
 */
test("Delivery ticker opens the right panel @delivery-ticker-link @delivery-card-priority-panel", async ({ page, context }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  const ports = readPorts();
  await seedElementCard(ports.mcpPort);
  try {
    // COM-1000 is the card's element, MOD-003 its plan (batch), SRC-BUG-397 its source; IMP-1 blocks it.
    const ids = { element: "COM-1000", plan: "MOD-003", source: "SRC-BUG-397", blocker: "IMP-1" };
    await page.route("**/mcp", async (route) => {
      const body = JSON.parse(route.request().postData() ?? "{}") as { id?: unknown; params?: { name?: string; arguments?: { window?: string } } };
      if (body.params?.name !== "delivery_board") return route.continue();
      const row = {
        element: ids.element,
        source: ids.source,
        plan: ids.plan,
        status: "reviewed",
        where_now: { state: "waiting", blocked_by: [ids.blocker] },
        last_plan_event: "task/queued",
        next_step: "claim_task",
        question_id: null,
      };
      const payload = { available: true, window: body.params.arguments?.window ?? "24h", lanes: [{ lane: "coding", count: 1, rows: [row] }] };
      await route.fulfill({
        contentType: "application/json",
        body: JSON.stringify({ jsonrpc: "2.0", id: body.id, result: { content: [{ type: "text", text: JSON.stringify(payload) }] } }),
      });
    });

    const tab = await openDeliveryTab(page);
    const panel = page.locator(".panel-right");
    const card = tab.locator("article.card").first();
    const tickers = card.getByTestId("element-link");
    await expect(tickers).toHaveText([ids.element]);
    await expect(card).not.toContainText(ids.source);
    await expect(card).not.toContainText(ids.plan);
    await expect(card).not.toContainText(ids.blocker);

    const title = await elementTitle(ports.mcpPort, ids.element);
    expect(title).not.toBe("");
    await tickers.click();
    await expect(panel, `${ids.element} opened in the right panel`).toContainText(title, { timeout: 15_000 });
    await expect(panel.getByTestId("card-priority-waits")).toHaveText(`waits for ${ids.blocker}`);
    await expect(tab).toBeVisible();

    // Ctrl/Cmd+click copies the id and leaves the panel and the URL unchanged.
    await page.waitForTimeout(1_500); // let the panel finish loading
    const panelBefore = await panel.innerText();
    const urlBefore = page.url();
    await tickers.click({
      modifiers: [process.platform === "darwin" ? "Meta" : "Control"],
    });
    await expect.poll(() => page.evaluate(() => navigator.clipboard.readText())).toBe(ids.element);
    expect(await panel.innerText()).toBe(panelBefore);
    expect(page.url()).toBe(urlBefore);
    await expect(tab).toBeVisible();

    await step(page, null, "delivery-ticker-link", { description: `${ids.element} tickers opened in the right panel` });
    await page.screenshot({ path: "test-results/delivery-ticker-link.png" });
  } finally {
    await deleteElementCard(ports.mcpPort);
  }
});

/**
 * Every Delivery card carries its lane state below the id and title; the old
 * corner status badge and priority facts stay off the card. No cards fails
 * the scenario.
 *
 * @implements CON-112
 * @implements WID-143
 * @implements CON-202
 */
test("Delivery card shows lane state without a corner badge or priority facts @delivery-status-corner @delivery-card-priority-panel", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await seedDeliveryBoard(page);
  const tab = await openDeliveryTab(page);
  const cards = tab.locator("article.card");
  const n = await cards.count();
  expect(n, "the Delivery view shows cards").toBeGreaterThan(0);

  for (let i = 0; i < n; i++) {
    const card = cards.nth(i);
    await page.mouse.move(0, 0);
    await expect(card.getByTestId("delivery-status-badge")).toHaveCount(0);
    const state = card.getByTestId("delivery-lane-state");
    await expect(state, `card ${i} has one lane state`).toHaveCount(1);
    await expect(state).toBeVisible();
    await expect(state).not.toHaveText("");
    await expect(card.getByTestId("element-link")).toHaveCount(1);
    await expect(card).not.toContainText(/priority|queue position|waits for|Raise|Lower/i);
    const [header, stateBox] = await Promise.all([
      card.locator("header").boundingBox(), state.boundingBox(),
    ]);
    expect(header && stateBox, `card ${i} header and state boxes`).toBeTruthy();
    expect(stateBox!.y, `card ${i} state sits below the header`).toBeGreaterThanOrEqual(header!.y + header!.height);

  }

  await step(page, null, "delivery-status-corner", { description: `${n} plain cards with lane states` });
  await page.screenshot({ path: "test-results/delivery-status-corner.png" });
});
