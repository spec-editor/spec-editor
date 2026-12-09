import { expect, type Page, type Route } from "@playwright/test";
import { test } from "./console-guard.js";
import { deletePerfElements, openView, readPorts, seedPerfElements } from "./helpers.js";

/**
 * S67 — the Time-axis «Inbox» tab counter counts only owner-audience items (CON-104).
 *
 * The `inbox` answer is stubbed at /mcp with fixed fixtures. The first answer
 * is held back: the counter shows no number, then 1. A journal write (a
 * throwaway element created and deleted over MCP) makes the open page re-ask
 * the feed over SSE, with no page reload: after a team-audience question and
 * a gate are added the counter stays 1; one more owner question makes it 2.
 * Every section holds exactly one counter.
 *
 * @implements WID-048
 * @implements COM-1011
 * @implements COM-176
 */
const STAMP = "2026-01-01T10:00:00.000Z";
const row = (id: string, audience: string, title = id) => ({ id, question: title, title, status: "open", audience, agent: "analyst", timestamp: STAMP });

interface Feed {
  owner: ReturnType<typeof row>[];
  team: ReturnType<typeof row>[];
}

/** A journal event the open page hears over SSE; resolves once the Inbox
 * feed it triggers has been answered. */
async function reloadInboxLive(page: Page): Promise<void> {
  const reloaded = page.waitForResponse(
    (r) => r.request().method() === "POST" && (r.request().postData() ?? "").includes('"name":"inbox"'),
    { timeout: 20_000 },
  );
  const { mcpPort } = readPorts();
  const ids = await seedPerfElements(mcpPort, 1);
  await deletePerfElements(mcpPort, ids);
  await reloaded;
}

test("S67 the Inbox counter ignores team and gate questions @inbox-badge-owner-audience", async ({ page }) => {
  const feed: Feed = { owner: [row("Q-FIX-OWNER-1", "owner")], team: [] };
  let release!: () => void;
  const held = new Promise<void>((resolve) => (release = resolve));
  let first = true;
  await page.route("**/mcp", async (route: Route) => {
    let body: { id?: number; params?: { name?: string } } | undefined;
    try {
      body = route.request().postDataJSON();
    } catch {
      body = undefined;
    }
    if (body?.params?.name !== "inbox") return route.continue();
    if (first) {
      first = false;
      await held;
    }
    const questions = [...feed.owner, ...feed.team];
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        jsonrpc: "2.0",
        id: body.id,
        result: {
          content: [
            {
              type: "text",
              text: JSON.stringify({
                open_count: questions.length,
                open_count_owner: feed.owner.length,
                open_count_team: feed.team.length,
                questions,
              }),
            },
          ],
        },
      }),
    });
  });

  await openView(page, "trace");
  const counter = page.locator('[data-spec-id="CON-103"]');
  const badge = counter.locator('[data-testid="axis-inbox-count"]');
  await expect(counter).toHaveCount(1);
  await expect(badge).toHaveCount(0);
  release();
  await expect(badge).toHaveText("1");

  // Follows REQ-417: only a view that shows the inbox re-reads it on a journal
  // event, so the live part runs with the Owner Inbox open.
  await counter.click();
  await expect(page.locator('[data-testid="view-inbox"]').first()).toBeVisible();
  await expect(badge).toHaveText("1");

  feed.team.push(row("Q-FIX-TEAM", "team", "[team:delivery] Which lane owns MOD-1?"), row("Q-FIX-GATE", "team", "[gate:plan:PLAN-1] Approve the plan?"));
  await reloadInboxLive(page);
  await expect(badge).toHaveText("1");

  feed.owner.push(row("Q-FIX-OWNER-2", "owner"));
  await reloadInboxLive(page);
  await expect(badge).toHaveText("2");

  for (const view of ["diagram", "board", "inbox"] as const) {
    await openView(page, view);
    await expect(page.locator('[data-spec-id="CON-103"]'), `${view}: one counter`).toHaveCount(1);
    await expect(page.locator('[data-spec-id="CON-103"] [data-testid="axis-inbox-count"]'), `${view}: owner count`).toHaveText("2");
  }
});

test("S67 the Inbox counter is neutral at zero and a click opens the Owner Inbox @inbox-badge-owner-audience", async ({ page }) => {
  await page.route("**/mcp", async (route: Route) => {
    let body: { id?: number; params?: { name?: string } } | undefined;
    try {
      body = route.request().postDataJSON();
    } catch {
      body = undefined;
    }
    if (body?.params?.name !== "inbox") return route.continue();
    const text = JSON.stringify({ open_count: 0, open_count_owner: 0, open_count_team: 0, questions: [] });
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ jsonrpc: "2.0", id: body.id, result: { content: [{ type: "text", text }] } }),
    });
  });

  await openView(page, "trace");
  const tile = page.locator('[data-testid="axis-inbox-tile"]');
  await expect(tile).toHaveCount(1);
  await expect(page.locator('[data-spec-id="WID-048"]')).toHaveCount(0);
  await tile.click();
  await expect(tile).toHaveAttribute("aria-selected", "true");
});
