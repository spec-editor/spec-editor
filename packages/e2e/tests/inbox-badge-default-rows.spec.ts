import { expect, type Route } from "@playwright/test";
import { test } from "./console-guard.js";
import { openView } from "./helpers.js";

/**
 * The App bar Inbox badge equals the Owner Inbox rows shown by default;
 * «Show handled by agents» reveals the hidden rows without changing the badge;
 * the badge is hidden at 0.
 *
 * @implements WID-048
 * @implements WID-082
 * @implements COM-176
 */
const STAMP = "2026-01-01T10:00:00.000Z";
const q = (id: string, handled: boolean) => ({ id, question: id, title: id, status: "open", audience: "owner", agent: "analyst", timestamp: STAMP, handled });

async function stubInbox(page: import("@playwright/test").Page, feed: () => ReturnType<typeof q>[]): Promise<void> {
  await page.route("**/mcp", async (route: Route) => {
    let body: { id?: number; params?: { name?: string } } | undefined;
    try {
      body = route.request().postDataJSON();
    } catch {
      body = undefined;
    }
    if (body?.params?.name !== "inbox") return route.continue();
    const questions = feed();
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        jsonrpc: "2.0",
        id: body.id,
        result: { content: [{ type: "text", text: JSON.stringify({ open_count: questions.length, open_count_owner: questions.filter((x) => !x.handled).length, open_count_team: 0, questions }) }] },
      }),
    });
  });
}

test("Inbox badge equals default rows, handled rows are revealed, badge hidden at 0 @inbox-badge-default-rows", async ({ page }) => {
  const items = [q("Q-DEF-1", false), q("Q-DEF-2", false), q("Q-HANDLED-1", true)];
  await stubInbox(page, () => items);

  await openView(page, "trace");
  const badge = page.locator('[data-spec-id="CON-103"] [data-testid="axis-inbox-count"]');
  await openView(page, "inbox");
  const view = page.locator('[data-testid="view-inbox"]');
  const rows = view.locator('.owner-inbox-screen-row');
  await expect(rows).toHaveCount(2);
  await expect(badge).toHaveText("2");

  await view.locator('[data-testid="inbox-show-handled"] input').check();
  await expect(rows).toHaveCount(3);
  await expect(view.locator('[data-question-id="Q-HANDLED-1"]')).toBeVisible();
  await expect(badge).toHaveText("2");

  await view.locator('[data-testid="inbox-show-handled"] input').uncheck();
  await expect(rows).toHaveCount(2);

  // Only handled items left: nothing is active, so the badge disappears.
  items.splice(0, items.length, q("Q-HANDLED-1", true));
  await page.reload();
  await openView(page, "inbox");
  await expect(rows).toHaveCount(0);
  await expect(badge).toHaveCount(0);
});
