import { expect, type Page, type Route } from "@playwright/test";
import { test } from "./console-guard.js";
import { readPorts } from "./helpers.js";

/**
 * S72 — the Inbox counters show the server's per-audience counts (CON-085,
 * CON-086) and a view= deep link of another pair opens the view on its own
 * pair (CON-087). The `inbox` answer is stubbed at /mcp with a fixture whose
 * `open_count_owner` / `open_count_team` differ from what its rows would give,
 * so any client-side counting shows up as a wrong number.
 *
 * @implements CON-085
 * @implements CON-086
 * @implements CON-087
 * @implements WID-048
 * @implements WID-044
 * @implements WID-012
 * @implements COM-1011
 * @implements COM-1012
 */
const STAMP = "2026-01-01T10:00:00.000Z";
const TEAM_TITLES = [
  "[team:delivery] Which lane owns MOD-1?",
  "[team:analysis] Split REQ-1 into two?",
  "[gate:plan:PLAN-1] Approve the plan?",
  "[team:delivery] Retry the failed task?",
  "[team:analysis] Is COM-1 still needed?",
  "[gate:plan:PLAN-2] Approve the plan?",
  "[team:delivery] Merge the two tasks?",
];

const teamRows = TEAM_TITLES.map((title, i) => ({
  id: `Q-S72-TEAM-${i + 1}`,
  question: title,
  title,
  status: "open",
  audience: "team",
  agent: "analyst",
  timestamp: STAMP,
}));

interface InboxAnswer {
  open_count: number;
  open_count_owner: number;
  open_count_team: number;
  questions: typeof teamRows;
}

async function stubInbox(page: Page, answer: InboxAnswer): Promise<void> {
  await page.route("**/mcp", async (route: Route) => {
    let body: { id?: number; params?: { name?: string } } | undefined;
    try {
      body = route.request().postDataJSON();
    } catch {
      body = undefined;
    }
    if (body?.params?.name !== "inbox") return route.continue();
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

/** Records every text the badge count ever holds, from the first paint. */
async function recordBadge(page: Page): Promise<void> {
  await page.addInitScript(() => {
    const seen: string[] = [];
    (window as unknown as { __badgeSeen: string[] }).__badgeSeen = seen;
    const sample = () => {
      const el = document.querySelector('[data-testid="axis-inbox-count"]');
      if (el) seen.push(el.textContent ?? "");
    };
    new MutationObserver(sample).observe(document, { childList: true, subtree: true, characterData: true });
  });
}

async function gotoAddress(page: Page, query: string): Promise<void> {
  const { baseUrl, mcpPort } = readPorts();
  await page.addInitScript(`window.__SPEC_EDITOR_MCP_PORT__=${mcpPort};`);
  await page.goto(`${baseUrl}?${query}`, { waitUntil: "load" });
}

/** CON-085: one value, open_count_owner, on every section and pair, never 0 first. */
test("S72 the badge paints the server's owner count on every pair, never 0 first @inbox-badge-one-value", async ({ page }) => {
  const OWNER_COUNT = 2;
  await stubInbox(page, { open_count: OWNER_COUNT + 7, open_count_owner: OWNER_COUNT, open_count_team: 7, questions: teamRows });
  await recordBadge(page);
  const count = page.locator('[data-spec-id="CON-103"] [data-testid="axis-inbox-count"]');

  const expectOneValue = async (where: string) => {
    await expect(count, `${where}: server owner count`).toHaveText(String(OWNER_COUNT));
    const seen = await page.evaluate(() => (window as unknown as { __badgeSeen: string[] }).__badgeSeen);
    const painted = seen.filter((t) => t !== "");
    expect(painted, `${where}: no value but the server's was painted`).toEqual(painted.map(() => String(OWNER_COUNT)));
  };

  await gotoAddress(page, "time=design&media=text&view=inbox");
  await expect(page.locator('[data-testid="view-inbox"]')).toBeVisible();
  await expectOneValue("design×text view=inbox");
  // The badge's appearance is independent of the registered view labels that
  // size the matrix. Capture its tile at a fixed component-fixture width.
  // Follows CON-085: toHaveScreenshot ignores a `style` option (only `stylePath`
  // is read), so the fixed width is a style tag; the next address drops it.
  await page.addStyleTag({ content: ".axis-inbox-tile { width: 106px !important; }" });
  await expect(page.locator('[data-spec-id="CON-103"]')).toHaveScreenshot("s72-axis-badge.png", {
    maxDiffPixelRatio: 0.02,
  });

  await gotoAddress(page, "time=run&media=image");
  await expectOneValue("Run×Image");

  for (const tab of ["Delivery", "Agents"]) {
    await gotoAddress(page, "time=design&media=dynamic");
    await page.getByRole("tab", { name: tab }).or(page.getByRole("button", { name: tab })).first().click();
    await expectOneValue(tab);
  }
});

/** CON-086: the header owner count is the server's open_count_owner; team-audience rows are not listed
 * until the WID-046 chip is selected, and the old Inbox team filter is gone. */
test("S72 the Inbox header shows the server's owner count, no team filter or team rows @inbox-server-counts", async ({ page }) => {
  await stubInbox(page, { open_count: 7, open_count_owner: 0, open_count_team: 7, questions: teamRows });
  await gotoAddress(page, "time=run&media=text&view=inbox");
  const view = page.locator('[data-testid="view-inbox"]');
  await expect(view).toBeVisible();
  await expect(page.locator('[data-testid="inbox-owner-count"]')).toContainText("(0)");
  await expect(view.locator('[data-testid="inbox-team-chip"]')).toHaveText("Team and technical (7)");
  await expect(page.getByTestId("inbox-team-filter")).toHaveCount(0);
  const list = view.locator(".owner-inbox-screen-list");
  await expect(list.locator('[data-audience="team"]')).toHaveCount(0);
  await expect(list.locator('[data-audience="owner"]')).toHaveCount(0);
});

/** CON-086 AC-3: one owner question beside seven team questions — header 1, only the owner row listed;
 * the WID-046 chip reads «Team and technical (7)» and selecting it lists the 7 team rows. */
test("S72 one owner question and seven team questions are counted apart @inbox-server-counts", async ({ page }) => {
  const ownerRow = { id: "Q-S72-OWNER-1", question: "Ship it?", title: "Ship it?", status: "open", audience: "owner", agent: "analyst", timestamp: STAMP };
  await stubInbox(page, { open_count: 8, open_count_owner: 1, open_count_team: 7, questions: [ownerRow, ...teamRows] as typeof teamRows });
  await gotoAddress(page, "time=run&media=text&view=inbox");
  const view = page.locator('[data-testid="view-inbox"]');
  await expect(view).toBeVisible();
  await expect(page.locator('[data-testid="inbox-owner-count"]')).toContainText("(1)");
  const list = view.locator(".owner-inbox-screen-list");
  await expect(list.locator('[data-audience="owner"]')).toHaveCount(1);
  await expect(list.locator('[data-audience="team"]')).toHaveCount(0);
  const chip = view.locator('.inbox-filter-bar [data-testid="inbox-team-chip"]');
  await expect(chip).toHaveText("Team and technical (7)");
  await chip.locator("input").check();
  await expect(list.locator('[data-audience="team"]')).toHaveCount(7);
});

/** CON-087: a view= deep link of another pair switches to the view's registered pair. */
test("S72 a view= deep link of another pair switches to the view's own pair @view-deeplink-pair", async ({ page }) => {
  await stubInbox(page, { open_count: 0, open_count_owner: 0, open_count_team: 0, questions: [] });
  // Inbox is registered on run × text; the address names design × text.
  // The diagram view must never be attached while the link is resolved.
  type Seen = { __diagramSeen: boolean };
  await page.addInitScript(() => {
    (window as unknown as Seen).__diagramSeen = false;
    new MutationObserver(() => {
      if (document.querySelector('[data-testid="view-diagram"]')) (window as unknown as Seen).__diagramSeen = true;
    }).observe(document, { childList: true, subtree: true });
  });
  await gotoAddress(page, "time=design&media=text&view=inbox");
  await expect(page.locator('[data-testid="view-inbox"]')).toBeVisible();
  expect(await page.evaluate(() => (window as unknown as Seen).__diagramSeen)).toBe(false);
  await expect(page).toHaveURL(/[?&]time=run(&|$)/);
  await expect(page).toHaveURL(/[?&]media=text(&|$)/);
  await expect(page).toHaveURL(/[?&]view=inbox(&|$)/);

  // Loaded on Run × Image with an element: the Inbox opens and element is kept.
  await gotoAddress(page, "time=run&media=image&view=inbox&element=MOD-1");
  await expect(page.locator('[data-testid="view-inbox"]')).toBeVisible();
  await expect(page).toHaveURL(/[?&]time=run(&|$)/);
  await expect(page).toHaveURL(/[?&]media=text(&|$)/);
  await expect(page).toHaveURL(/[?&]element=MOD-1(&|$)/);
});
