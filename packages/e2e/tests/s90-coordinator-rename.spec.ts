import { expect, type Route } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl, openView, step } from "./helpers.js";

/**
 * S90 — canonical coordinator names (REQ-168, SRC-609): the Inbox keeps the
 * question team tags [team:delivery] and [team:analysis] unchanged for the
 * questions delivery-coordinator and analysis-coordinator raised, and the
 * Delivery board names the coordinator in the plan trail (its task id
 * delivery-coordinator-<hash>). The inbox feed and the `delivery_board` call
 * are stubbed; no console error is raised on the way.
 *
 * @implements REQ-168
 */
const STAMP = "2026-10-19T09:00:00.000Z";
const TASK = "delivery-coordinator-ab12cd34";
const OLD_NAMES = /project-manager|analyst-manager/;

const QUESTIONS = [
  {
    id: "Q-9001",
    kind: "question",
    title: "CON-071: acceptance keeps failing",
    text: "[team:delivery][CON-071] acceptance keeps failing after 4 rounds",
    status: "open",
    audience: "team",
    options: ["retry", "close"],
    timestamp: STAMP,
    sourceLabel: "delivery-coordinator",
    sourceKind: "agent",
  },
  {
    id: "Q-9002",
    kind: "question",
    title: "SRC-609: has the owner approved intake?",
    text: "[team:analysis][SRC-609] has the owner approved intake?",
    status: "open",
    audience: "team",
    options: ["yes", "no"],
    timestamp: STAMP,
    sourceLabel: "analysis-coordinator",
    sourceKind: "agent",
  },
];

const BOARD = {
  window: "24h",
  lanes: [
    {
      lane: "manager",
      count: 1,
      rows: [
        {
          element: "REQ-168",
          source: "SRC-609",
          plan: "PLAN-REQ-168-ab12cd34",
          where_now: { state: "running", task_id: TASK },
          last_plan_event: STAMP,
          title: "Canonical role names",
          next_step: null,
          question_id: null,
          status: "reviewed",
        },
      ],
    },
  ],
};

test("S90 Inbox team tags and Delivery plan trail use the canonical coordinator names @coordinator-rename", async ({ page }) => {
  const consoleErrors: string[] = [];
  page.on("console", (msg) => {
    if (msg.type() === "error") consoleErrors.push(msg.text());
  });
  await page.addInitScript((items) => {
    let shell: unknown;
    Object.defineProperty(window, "__specEditor", {
      configurable: true,
      get: () => shell,
      set: (value: { api: { registerOwnerInboxSource: (s: () => Promise<unknown[]>) => void } }) => {
        shell = value;
        value.api.registerOwnerInboxSource(async () => items);
      },
    });
  }, QUESTIONS);
  await page.route("**/mcp", async (route: Route) => {
    let body: { id?: number; params?: { name?: string } } | undefined;
    try {
      body = route.request().postDataJSON();
    } catch {
      body = undefined;
    }
    if (body?.params?.name !== "delivery_board") return route.continue();
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ jsonrpc: "2.0", id: body.id, result: { content: [{ type: "text", text: JSON.stringify(BOARD) }] } }),
    });
  });

  // Inbox: the team tags read [team:delivery] and [team:analysis].
  await openView(page, "inbox");
  const inbox = page.locator('[data-testid="view-inbox"]');
  await inbox.locator('[data-testid="inbox-team-chip"] input').check();
  const chipOf = (id: string) => inbox.locator(`.owner-inbox-screen-row[data-question-id="${id}"] .owner-inbox-screen-row-chip`);
  await expect(chipOf("Q-9001")).toHaveText("team · delivery");
  await expect(chipOf("Q-9002")).toHaveText("team · analysis");
  await expect(inbox).not.toContainText(OLD_NAMES);
  await step(page, null, "coordinator-rename-inbox", { description: "team tags unchanged" });

  // Delivery board: the plan trail names the coordinator.
  await openElementViewByUrl(page, { time: "design", media: "dynamic", window: "24h" });
  await page.getByRole("tab", { name: "Delivery" }).or(page.getByRole("button", { name: "Delivery" })).first().click();
  const board = page.getByTestId("delivery-board");
  const row = board.locator('[data-testid="delivery-row"]').filter({ hasText: "REQ-168" }).first();
  await row.hover();
  await expect(row.getByTestId("delivery-where-now")).toContainText(TASK, { timeout: 15_000 });
  await expect(board).not.toContainText(OLD_NAMES);
  await step(page, null, "coordinator-rename-delivery", { description: "plan trail names delivery-coordinator" });

  expect(consoleErrors, "no console error").toEqual([]);
});
