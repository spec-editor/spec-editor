import { expect, type Route } from "@playwright/test";
import { test } from "./console-guard.js";
import { openView } from "./helpers.js";

/**
 * AC-20 of WID-044 (COM-176): a stubbed feed of one owner question and one
 * team-audience technical question lists 1 row with data-audience owner; the
 * team question is never listed and there is no «Team questions» chip.
 *
 * @implements WID-044
 * @implements COM-176
 */
test("Inbox lists owner decisions only @inbox-no-team-rows", async ({ page }, testInfo) => {
  await page.addInitScript(() => {
    const at = (minute: number) => `2026-01-01T10:${String(minute).padStart(2, "0")}:00.000Z`;
    const row = (id: string, kind: string, audience: string | undefined, minute: number) => ({
      id,
      kind,
      title: id,
      text: id,
      status: "open",
      audience,
      timestamp: at(minute),
      sourceLabel: "analyst",
      sourceKind: "agent",
    });
    const items = [
      row("Q-E2E-OWNER", "question", "owner", 1),
      row("Q-E2E-TEAM-ENV", "question", "team", 2),
    ];
    let shell: unknown;
    Object.defineProperty(window, "__specEditor", {
      configurable: true,
      get: () => shell,
      set: (value: { api: { registerOwnerInboxSource: (s: () => Promise<unknown[]>) => void } }) => {
        shell = value;
        value.api.registerOwnerInboxSource(async () => items);
      },
    });
  });

  await openView(page, "inbox");
  const view = page.locator('[data-testid="view-inbox"]');
  const list = view.locator(".owner-inbox-screen-list");
  const rows = list.locator(".owner-inbox-screen-row");

  await expect(rows.filter({ hasText: "Q-E2E-OWNER" })).toBeVisible();
  await expect(rows.filter({ hasText: "Q-E2E-TEAM-ENV" })).toHaveCount(0);
  const ids = await list.locator(".owner-inbox-screen-row-id").allInnerTexts();
  expect(ids.filter((t) => t.startsWith("Q-E2E-"))).toEqual(["Q-E2E-OWNER"]);

  await expect(page.getByTestId("inbox-team-filter")).toHaveCount(0);
  await expect(list).toHaveAttribute("data-spec-id", "WID-044");
  await expect(list.locator(".owner-inbox-screen-row:not([data-audience='owner'])")).toHaveCount(0);
  await expect(list.locator('[data-audience="team"]')).toHaveCount(0);
  await expect(page.locator('[role="alert"]:not(#__next-route-announcer__), .toast-error, [data-testid="error-toast"]')).toHaveCount(0);

  await testInfo.attach("inbox-no-team-rows", { body: await view.screenshot(), contentType: "image/png" });
});

/**
 * AC-18 of WID-044: a stubbed feed of 2 owner questions and 5 technical rows
 * (team question, team gate, failed plan, blocked work, release hold) lists
 * only the 2 owner rows, and the INBOX tile count reads 2.
 *
 * @implements WID-044
 * @implements COM-176
 */
test("Inbox shows owner product decisions only @inbox-owner-decisions-only @inbox-no-team-rows", async ({ page }, testInfo) => {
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
  await page.addInitScript(() => {
    const at = (minute: number) => `2026-01-01T10:${String(minute).padStart(2, "0")}:00.000Z`;
    const row = (id: string, kind: string, audience: string | undefined, minute: number) => ({
      id,
      kind,
      title: id,
      text: id,
      status: "open",
      audience,
      timestamp: at(minute),
      sourceLabel: "analyst",
      sourceKind: "agent",
    });
    const items = [
      row("Q-E2E-OWNER-SCOPE", "question", "owner", 7),
      row("Q-E2E-OWNER-RELEASE", "question", "owner", 6),
      row("Q-E2E-TEAM-ENV", "question", "team", 5),
      row("GATE-E2E-TEAM", "gate", "team", 4),
      row("F-E2E-FAILED", "failed", undefined, 3),
      row("B-E2E-BLOCKED", "blocked", undefined, 2),
      row("B-E2E-RELEASE-HOLD", "blocked", undefined, 1),
    ];
    let shell: unknown;
    Object.defineProperty(window, "__specEditor", {
      configurable: true,
      get: () => shell,
      set: (value: { api: { registerOwnerInboxSource: (s: () => Promise<unknown[]>) => void } }) => {
        shell = value;
        value.api.registerOwnerInboxSource(async () => items);
      },
    });
  });

  await openView(page, "inbox");
  const view = page.locator('[data-testid="view-inbox"]');
  const list = view.locator(".owner-inbox-screen-list");
  const rows = list.locator(".owner-inbox-screen-row");

  await expect(rows.filter({ hasText: "Q-E2E-OWNER-SCOPE" })).toBeVisible();
  await expect(rows).toHaveCount(2);
  const ids = await list.locator(".owner-inbox-screen-row-id").allInnerTexts();
  expect(ids).toEqual(["Q-E2E-OWNER-SCOPE", "Q-E2E-OWNER-RELEASE"]);
  await expect(list.locator(".owner-inbox-screen-row:not([data-audience='owner'])")).toHaveCount(0);
  await expect(page.locator('[data-testid="axis-inbox-count"]')).toHaveText("2");
  await expect(page.locator('[role="alert"]:not(#__next-route-announcer__), .toast-error, [data-testid="error-toast"]')).toHaveCount(0);

  await testInfo.attach("inbox-owner-decisions-only", { body: await view.screenshot(), contentType: "image/png" });
});
