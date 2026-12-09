import { expect, type Page, type Route } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl } from "./helpers.js";

/**
 * S59 — main screen with the Inbox open: the Inbox tile is the only active
 * tile, TEXT is the only marked media, column 3 is empty, and the screen is
 * compared with a baseline. Run with `--grep @inbox-own-address`.
 *
 * @implements CON-114
 * @implements WID-012
 */
const matrix = (page: Page) => page.locator('[data-spec-id="WID-012"]');

/** Answers the `inbox` feed request at /mcp with two fixed owner questions. */
async function stubInboxFeed(page: Page): Promise<void> {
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
        result: { content: [{ type: "text", text: JSON.stringify({ open_count: 2, open_count_owner: 2, open_count_team: 0, questions: [] }) }] },
      }),
    });
  });
}

test.use({ viewport: { width: 1440, height: 900 } });

test("main screen with the Inbox open screenshot @inbox-own-address", async ({ page }) => {
  await stubInboxFeed(page);
  await openElementViewByUrl(page, { time: "design", media: "text" });
  await matrix(page).locator('[data-testid="axis-inbox-tile"]').click();
  await expect(page.locator('[data-testid="view-inbox"]').first()).toBeVisible();
  await expect(matrix(page).locator('[data-testid="axis-inbox-tile"]')).toHaveAttribute("aria-selected", "true");
  await expect(matrix(page).locator('[data-testid="axis-time-design"]')).toHaveAttribute("aria-selected", "false");
  await expect(matrix(page).locator('[data-testid="axis-time-run"]')).toHaveAttribute("aria-selected", "false");
  await expect(matrix(page).locator('[data-testid="axis-media-text"]')).toHaveAttribute("aria-selected", "true");
  await expect(matrix(page).locator('[data-axis-cell="3"][aria-selected="true"]')).toHaveCount(0);
  await page.mouse.move(0, 600);
  // the rest of the main column carries clocks and loading spinners, so only the axis matrix is compared
  await expect(matrix(page)).toHaveScreenshot("main-screen-inbox-open.png");
});
