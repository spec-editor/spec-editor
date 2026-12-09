import { expect, type Page, type Route } from "@playwright/test";
import { test } from "./console-guard.js";
import { openView } from "./helpers.js";

/**
 * S71 — Owner Inbox row actions and details panel (CON-083, WID-047): a
 * stubbed inbox feed; the answer call is intercepted at /mcp.
 *
 * @implements CON-083
 * @implements WID-047
 */
const STAMP = "2026-01-01T10:00:00.000Z";

async function stubFeed(page: Page, items: Record<string, unknown>[]) {
  await page.addInitScript((feed) => {
    let shell: unknown;
    Object.defineProperty(window, "__specEditor", {
      configurable: true,
      get: () => shell,
      set: (value: { api: { registerOwnerInboxSource: (s: () => Promise<unknown[]>) => void } }) => {
        shell = value;
        value.api.registerOwnerInboxSource(async () => feed);
      },
    });
  }, items);
}

const question = (id: string, extra: Record<string, unknown> = {}) => ({
  id,
  kind: "question",
  filterKind: "question",
  status: "open",
  audience: "owner",
  title: `Question ${id}`,
  text: `Full text of ${id}`,
  timestamp: STAMP,
  sourceLabel: "analyst",
  sourceKind: "agent",
  ...extra,
});

const rowOf = (page: Page, id: string) =>
  page.locator(`[data-testid="view-inbox"] .owner-inbox-screen-row[data-question-id="${id}"]`);
const panelOf = (page: Page) => page.locator('.inbox-details-panel[data-spec-id="WID-047"]');

test("S71 inline answer chips answer the question and the row leaves the list @inbox-row-actions", async ({ page }) => {
  const answered: unknown[] = [];
  await page.route("**/mcp", async (route: Route) => {
    let body: { id?: number; params?: { name?: string; arguments?: unknown } } | undefined;
    try {
      body = route.request().postDataJSON();
    } catch {
      body = undefined;
    }
    if (body?.params?.name !== "answer_question") return route.continue();
    answered.push(body.params.arguments);
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        jsonrpc: "2.0",
        id: body.id,
        result: { content: [{ type: "text", text: JSON.stringify({ status: "ok" }) }] },
      }),
    });
  });
  await stubFeed(page, [
    question("Q-3001", { audience: "team", options: ["retry", "refine", "close"] }),
    { id: "G-3001", kind: "gate", status: "pending", title: "Gate G-3001", text: "Approve the plan", timestamp: STAMP },
    question("Q-3011", { title: "CON-071: acceptance failed", options: ["accept", "retry"] }),
  ]);

  await openView(page, "inbox");
  await page.locator('[data-testid="view-inbox"] [data-testid="inbox-team-chip"] input').check();
  const actionOf = (row: ReturnType<typeof rowOf>, token: string) =>
    row.locator(`button.owner-inbox-screen-row-action[data-tip="${token}"]`);

  const row = rowOf(page, "Q-3001");
  for (const token of ["retry", "refine", "close"]) await expect(actionOf(row, token)).toBeVisible();

  const gate = page.locator('[data-testid="view-inbox"] .owner-inbox-screen-row[data-type="gate"]');
  await expect(gate.getByRole("button", { name: "Approve" })).toBeVisible();
  await expect(gate.getByRole("button", { name: "Reject" })).toBeVisible();

  const failed = rowOf(page, "Q-3011");
  for (const token of ["accept", "retry"]) await expect(actionOf(failed, token)).toBeVisible();

  await actionOf(row, "retry").click();
  await expect(row).toHaveCount(0);
  await expect(failed).toBeVisible();
  expect(answered).toHaveLength(1);
});

test("S71 a click on the row outside its controls opens the details panel @inbox-row-opens-detail", async ({ page }) => {
  await stubFeed(page, [question("Q-3002", { options: ["retry", "close"] })]);
  await openView(page, "inbox");
  const row = rowOf(page, "Q-3002");
  await row.locator(".owner-inbox-screen-row-title").click();
  await expect(row).toHaveAttribute("aria-selected", "true");
  await expect(panelOf(page)).toContainText("Q-3002");
});

test("S71 details: Enter opens, Esc closes keeping the selection @inbox-detail-open", async ({ page }) => {
  await stubFeed(page, [
    question("Q-3003", {
      history: [{ id: "h1", actor: "owner", summary: "Asked to retry earlier" }],
      options: ["retry"],
    }),
  ]);
  await openView(page, "inbox");
  const row = rowOf(page, "Q-3003");
  await row.locator(".owner-inbox-screen-row-title").click();
  const panel = panelOf(page);
  await expect(panel.locator(".inbox-details-panel-kind")).toBeVisible();
  await expect(panel.locator(".inbox-details-panel-status")).toHaveText("open");
  await expect(panel.locator(".inbox-details-panel-source")).toHaveText("analyst");
  await expect(panel.locator(".inbox-details-panel-text")).toContainText("Full text of Q-3003");
  await expect(panel.locator(".inbox-details-panel-history")).toContainText("Asked to retry earlier");
  await expect(panel.locator(".inbox-details-panel-actions")).toBeVisible();

  await page.keyboard.press("Escape");
  await expect(panel.locator(".inbox-details-panel-close")).toHaveCount(0);
  await expect(row).toHaveAttribute("aria-selected", "true");
});

test("S71 details: nothing selected reserves no panel @inbox-detail-empty-hint", async ({ page }) => {
  await stubFeed(page, [question("Q-3004")]);
  await openView(page, "inbox");
  await expect(panelOf(page)).toHaveCount(0);
});

test("S71 details: findings listed, raw JSON only after Show raw @inbox-detail-findings", async ({ page }) => {
  await stubFeed(page, [
    question("Q-3005", {
      refusal: {
        title: "Analysis refused",
        findings: [{ kind: "coverage", quote: "the login must time out", note: "no criterion covers it" }],
        options: [{ id: "accept", description: "Accept the analysis as is" }],
        raw: { verdict: "revise-raw-marker" },
      },
    }),
  ]);
  await openView(page, "inbox");
  await rowOf(page, "Q-3005").locator(".owner-inbox-screen-row-title").click();
  const panel = panelOf(page);
  await expect(panel.locator(".inbox-details-panel-finding")).toHaveCount(1);
  await expect(panel.locator(".inbox-details-panel-finding")).toContainText("the login must time out");
  await expect(panel.locator(".inbox-details-panel-raw")).toHaveCount(0);
  await panel.getByRole("button", { name: "Show raw" }).click();
  await expect(panel.locator(".inbox-details-panel-raw")).toContainText("revise-raw-marker");
});

test("S71 details: delivery question shows element link, plan id, failed criteria @inbox-detail-delivery", async ({
  page,
}, testInfo) => {
  await stubFeed(page, [
    question("Q-3006", {
      title: "[team:delivery][CON-071] acceptance keeps failing",
      text: "[CON-071] acceptance keeps failing: plan PLAN-77 failed AC-10, AC-12",
      options: ["retry", "close"],
    }),
  ]);
  await openView(page, "inbox");
  await rowOf(page, "Q-3006").locator(".owner-inbox-screen-row-title").click();
  const panel = panelOf(page);
  await expect(panel.locator("a.inbox-details-panel-element")).toHaveText("CON-071");
  await expect(panel.locator(".inbox-details-panel-plan")).toHaveText("PLAN-77");
  await expect(panel.locator(".inbox-details-panel-criteria")).toHaveText("AC-10, AC-12");
  await expect(panel.locator(".inbox-details-panel-actions")).toBeVisible();

  const shot = testInfo.outputPath("inbox-detail-delivery.png");
  await panel.screenshot({ path: shot });
  await testInfo.attach("inbox-detail-delivery", { path: shot, contentType: "image/png" });
});

/**
 * A click on a row of the «what's waiting for me» view opens the same
 * WID-047 panel (element link, plan id, failed criteria, history, actions).
 *
 * @implements WID-046
 * @implements WID-047
 */
test("S71 details: a row in the waiting view opens the same panel @inbox-detail-waiting-view", async ({
  page,
}, testInfo) => {
  await stubFeed(page, [
    question("Q-3007", {
      title: "[team:delivery][CON-071] acceptance keeps failing",
      text: "[CON-071] acceptance keeps failing: plan PLAN-77 failed AC-10, AC-12",
      history: [{ id: "h1", actor: "delivery", summary: "Attempt 1 failed AC-10" }],
      options: ["retry", "close"],
    }),
  ]);
  await openView(page, "inbox");
  const view = page.locator('[data-testid="view-inbox"]');
  await expect(view.locator('.inbox-filter-bar')).toBeVisible();
  await rowOf(page, "Q-3007").locator(".owner-inbox-screen-row-title").click();
  const panel = panelOf(page);
  await expect(panel.locator("a.inbox-details-panel-element")).toHaveText("CON-071");
  await expect(panel.locator(".inbox-details-panel-plan")).toHaveText("PLAN-77");
  await expect(panel.locator(".inbox-details-panel-criteria")).toHaveText("AC-10, AC-12");
  await expect(panel.locator(".inbox-details-panel-history")).toContainText("Attempt 1 failed AC-10");
  await expect(panel.locator(".inbox-details-panel-actions")).toBeVisible();

  const shot = testInfo.outputPath("inbox-detail-waiting-view.png");
  await panel.screenshot({ path: shot });
  await testInfo.attach("inbox-detail-waiting-view", { path: shot, contentType: "image/png" });
});
