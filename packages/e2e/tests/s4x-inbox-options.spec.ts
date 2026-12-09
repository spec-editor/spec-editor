import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { openView } from "./helpers.js";

/**
 * S4x — Inbox question rows: answer chips for fixed-answer questions, the
 * free-text field only for option-less questions (WID-045, CON-064, CON-066).
 *
 * Three plugin-shaped question items are registered through the shell's
 * public `registerOwnerInboxSource` before the first Inbox load: a gate
 * question with options [approve, reject], a question with options and
 * free_text_allowed, and a question with no options.
 *
 * @implements WID-045
 * @implements CON-064
 * @implements CON-066
 */
const FIXED = "Q-E2E-FIXED";
const OTHER = "Q-E2E-OTHER";
const FREE = "Q-E2E-FREE";

test("S4x inbox options: chips for fixed answers, text field only without options @inbox-options", async ({ page }) => {
  await page.addInitScript(
    ({ fixed, other, free }) => {
      const now = Date.now();
      const base = { kind: "question", status: "open", sourceLabel: "MOD-1", sourceKind: "delivery-element" };
      const items = [
        { ...base, id: fixed, title: "Gate question", text: "Approve the gate?", options: ["approve", "reject"], timestamp: new Date(now - 3000).toISOString() },
        { ...base, id: other, title: "Open choice", text: "Pick or explain", options: ["accept", "retry"], freeTextAllowed: true, timestamp: new Date(now - 2000).toISOString() },
        { ...base, id: free, title: "Free question", text: "What is the name?", options: [], timestamp: new Date(now - 1000).toISOString() },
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
    },
    { fixed: FIXED, other: OTHER, free: FREE },
  );

  await openView(page, "inbox");
  const list = page.locator('[data-testid="view-inbox"] .owner-inbox-screen-list');
  const rowOf = (id: string) =>
    list.locator(".owner-inbox-screen-row").filter({ has: page.locator(".owner-inbox-screen-row-id", { hasText: id }) });
  const input = (id: string) => rowOf(id).getByPlaceholder("Your answer…");

  // Fixed answers: one chip per option, raw token as the tip, no text field.
  const fixed = rowOf(FIXED);
  await expect(fixed).toBeVisible();
  await expect(fixed.getByRole("button", { name: "Approve" })).toHaveAttribute("data-tip", "approve");
  await expect(fixed.getByRole("button", { name: "Reject" })).toHaveAttribute("data-tip", "reject");
  await expect(fixed.getByRole("button", { name: "Answer" })).toHaveCount(0);
  await expect(input(FIXED)).toHaveCount(0);

  // free_text_allowed: chips plus Other…, which reveals the field.
  const other = rowOf(OTHER);
  await expect(other.getByRole("button", { name: "Accept as is" })).toBeVisible();
  await expect(other.getByRole("button", { name: "Retry analysis" })).toBeVisible();
  await expect(input(OTHER)).toHaveCount(0);
  await other.getByRole("button", { name: "Other…" }).click();
  await expect(input(OTHER)).toBeVisible();

  // No options: Answer with the free-text field, no chips and no Other….
  const free = rowOf(FREE);
  await expect(free.getByRole("button", { name: "Answer" })).toBeVisible();
  await expect(free.getByRole("button", { name: "Other…" })).toHaveCount(0);
  await free.getByRole("button", { name: "Answer" }).click();
  await expect(input(FREE)).toBeVisible();
});
