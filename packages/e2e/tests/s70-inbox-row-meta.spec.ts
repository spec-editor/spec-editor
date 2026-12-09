import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { openView } from "./helpers.js";

/**
 * S70 — Inbox row meta (CON-148): a stubbed feed with two open owner
 * questions. The first knows its spend and feature; the second knows
 * neither and has no timestamp. Each row shows the asked date, the waiting
 * time, the cost so far and the feature label, and an unknown value is a
 * dash, never zero.
 *
 * @implements CON-148
 */
const KNOWN = "Q-9101";
const UNKNOWN = "Q-9102";
const FEATURE = "Owner Inbox";

test("S70 Inbox rows show asked date, waiting time, cost and feature @inbox-row-meta", async ({ page }, testInfo) => {
  await page.addInitScript(
    ({ known, unknown, feature, asked }) => {
      const items = [
        {
          id: known,
          kind: "question",
          title: "Keep the archived sources in the export?",
          text: "Keep the archived sources in the export?",
          status: "open",
          audience: "owner",
          options: ["yes", "no"],
          timestamp: asked,
          sourceLabel: "analyst",
          sourceKind: "agent",
          costUsd: 1.25,
          feature,
        },
        {
          id: unknown,
          kind: "question",
          title: "Which currency should the report use?",
          text: "Which currency should the report use?",
          status: "open",
          audience: "owner",
          options: ["EUR", "USD"],
          sourceLabel: "analyst",
          sourceKind: "agent",
        },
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
    { known: KNOWN, unknown: UNKNOWN, feature: FEATURE, asked: new Date(Date.now() - 3 * 3_600_000).toISOString() },
  );

  await openView(page, "inbox");
  const view = page.locator('[data-testid="view-inbox"]');

  const known = view.locator(`.owner-inbox-screen-row[data-question-id="${KNOWN}"]`);
  await expect(known).toBeVisible();
  await expect(known.locator('[data-testid="inbox-row-date"]')).not.toHaveText("—");
  await expect(known.locator('[data-testid="inbox-row-date"]')).toHaveText(/\d/);
  await expect(known.locator('[data-testid="inbox-row-wait"]')).toHaveText("3 h");
  await expect(known.locator('[data-testid="inbox-row-cost"]')).toHaveText("$1.25");
  await expect(known.locator('[data-testid="inbox-row-feature"]')).toHaveText(FEATURE);

  const unknown = view.locator(`.owner-inbox-screen-row[data-question-id="${UNKNOWN}"]`);
  await expect(unknown).toBeVisible();
  for (const hook of ["inbox-row-date", "inbox-row-wait", "inbox-row-cost", "inbox-row-feature"]) {
    await expect(unknown.locator(`[data-testid="${hook}"]`)).toHaveText("—");
  }

  await testInfo.attach("inbox-row-meta", { body: await view.screenshot(), contentType: "image/png" });
});
