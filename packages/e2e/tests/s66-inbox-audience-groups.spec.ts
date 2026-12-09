import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { openView } from "./helpers.js";

/**
 * S66 — Inbox shows owner rows only (WID-044).
 *
 * The OSS stand holds one open team-audience question of its own; a
 * plugin-shaped source (the shell's public `registerOwnerInboxSource`) adds an
 * owner product question, two team-audience questions, a pending gate, a live
 * failed plan and an abandoned one. No team row is listed and there is no
 * «Team questions» chip; failed plans are not listed at all.
 *
 * @implements WID-044
 * @implements COM-1011
 */
const OWNER_Q = "Q-E2E-OWNER-PRODUCT";
const TEAM_Q1 = "Q-E2E-TEAM-1";
const TEAM_Q2 = "Q-E2E-TEAM-2";
const GATE = "GATE-E2E-AUDIENCE";
const LIVE = "PLAN-E2E-AUDIENCE-LIVE";
const ABANDONED = "PLAN-E2E-AUDIENCE-ABANDONED";

test("S66 Inbox rows are grouped by audience @inbox-audience-groups", async ({ page }, testInfo) => {
  await page.addInitScript(
    ({ ownerQ, teamQ1, teamQ2, gate, live, abandoned }) => {
      const at = (minute: number) => `2026-01-01T10:${String(minute).padStart(2, "0")}:00.000Z`;
      const question = (id: string, audience: "owner" | "team", title: string, minute: number) => ({
        id,
        kind: "question",
        title,
        text: title,
        status: "open",
        audience,
        timestamp: at(minute),
        sourceLabel: "analyst",
        sourceKind: "agent",
      });
      const items = [
        question(ownerQ, "owner", "Owner product question", 6),
        question(teamQ1, "team", "Team question one", 5),
        question(teamQ2, "team", "Team question two", 4),
        {
          id: gate,
          kind: "gate",
          title: "Pending gate",
          text: "awaiting decision",
          status: "pending",
          timestamp: at(3),
          sourceLabel: "MOD-1",
          sourceKind: "delivery-element",
        },
        {
          id: live,
          kind: "failed",
          title: "Live plan with a failed task",
          text: "current plan, no later success",
          status: "in_progress",
          timestamp: at(2),
          sourceLabel: "MOD-1",
          sourceKind: "delivery-element",
          elementStatus: "reviewed",
          planNotCurrent: false,
          laterSuccess: false,
          planElementStatuses: ["reviewed"],
        },
        {
          id: abandoned,
          kind: "failed",
          title: "Abandoned plan with failed tasks",
          text: "in_progress plan of a confirmed element",
          status: "in_progress",
          timestamp: at(1),
          sourceLabel: "MOD-1",
          sourceKind: "delivery-element",
          elementStatus: "confirmed",
          planNotCurrent: true,
          laterSuccess: false,
          planElementStatuses: ["confirmed"],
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
    { ownerQ: OWNER_Q, teamQ1: TEAM_Q1, teamQ2: TEAM_Q2, gate: GATE, live: LIVE, abandoned: ABANDONED },
  );

  await openView(page, "inbox");
  const view = page.locator('[data-testid="view-inbox"]');
  const list = view.locator(".owner-inbox-screen-list");
  const rows = list.locator(".owner-inbox-screen-row");
  const rowOf = (id: string) => rows.filter({ has: page.locator(".owner-inbox-screen-row-id", { hasText: id }) });

  await expect(rowOf(OWNER_Q)).toBeVisible();
  await expect(rowOf(OWNER_Q)).toHaveAttribute("data-audience", "owner");

  // No team row in any group, no chip.
  await expect(list.locator('[data-audience="team"]')).toHaveCount(0);
  await expect(view.getByTestId("inbox-team-filter")).toHaveCount(0);
  await expect(rowOf(TEAM_Q1)).toHaveCount(0);
  await expect(rowOf(TEAM_Q2)).toHaveCount(0);
  await expect(rowOf(GATE)).toHaveCount(0);
  const audiences = await rows.evaluateAll((els) => els.map((el) => el.getAttribute("data-audience")));
  expect(audiences.every((a) => a === "owner")).toBe(true);

  // Failed plans belong to the Ops screen, live or abandoned.
  await expect(rowOf(LIVE)).toHaveCount(0);
  await expect(rowOf(ABANDONED)).toHaveCount(0);

  await view.screenshot({ path: testInfo.outputPath("inbox-owner-rows.png") });
});
