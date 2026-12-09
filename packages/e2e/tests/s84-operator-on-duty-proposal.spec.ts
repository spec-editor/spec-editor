import { expect, type Route } from "@playwright/test";
import { test } from "./console-guard.js";
import { openView, step } from "./helpers.js";

/**
 * S84 — COM-1569.propose_escalation_answer: the Inbox row of an escalation
 * question shows the operator-on-duty proposal, the answerer actor and the
 * evidence; the duty panel shows auto_answer_agreement per class and
 * auto_answers_per_day. The console guard fails the test on a console error.
 * The stubbed question is owner-audience: the Inbox lists owner decisions
 * only and has no team filter (WID-044 AC-20).
 *
 * @implements COM-1569
 */
const QUESTION = "Q-4801";
const day = (i: number) => new Date(Date.UTC(2026, 9, 1 + i, 12)).toISOString();
const KPI_VALUES = {
  "auto_answer_agreement.3b": { target: 90, direction: "max", tolerance: 10, unit: "%", value: 95, deviation: false, history: [{ day: day(0).slice(0, 10), value: 95 }] },
  "auto_answer_agreement.3d": { target: 90, direction: "max", tolerance: 10, unit: "%", value: 50, deviation: true, history: [{ day: day(0).slice(0, 10), value: 50 }] },
  auto_answers_per_day: { target: 5, direction: "max", tolerance: 50, value: 4, deviation: false, history: [{ day: day(0).slice(0, 10), value: 4 }] },
};

test("S84 Inbox shows proposal, actor and evidence; Ops KPI per class @operator-on-duty-proposal", async ({ page }) => {
  await page.route("**/mcp", async (route: Route) => {
    let body: { id?: number; params?: { name?: string; arguments?: Record<string, unknown> } } | undefined;
    try {
      body = route.request().postDataJSON();
    } catch {
      body = undefined;
    }
    if (body?.params?.name !== "kpi_values") return route.fallback();
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        jsonrpc: "2.0",
        id: body.id,
        result: { content: [{ type: "text", text: JSON.stringify({ kpi_values: KPI_VALUES }) }] },
      }),
    });
  });
  await page.addInitScript(
    ({ id }) => {
      const items = [
        {
          id,
          kind: "question",
          title: "CON-071: criterion_selects_nothing",
          text: "[team:delivery][CON-071] criterion_selects_nothing",
          status: "open",
          audience: "owner",
          options: ["retry", "dismiss"],
          timestamp: "2026-01-01T10:00:00.000Z",
          sourceLabel: "delivery-coordinator",
          sourceKind: "agent",
          proposal: {
            answer: "retry",
            class: "3b",
            actor: "agent:operator-on-duty",
            confidence: 0.9,
            evidence: [{ command: "pytest -k x", exit_code: 0, output_tail: "1 passed" }],
          },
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
    { id: QUESTION },
  );

  await openView(page, "inbox");
  const view = page.locator('[data-testid="view-inbox"]');

  // The stubbed question is tagged [team:delivery]: its row sits behind «Team and technical».
  await view.locator('[data-testid="inbox-team-chip"] input').check();
  const row = view.locator(`.owner-inbox-screen-row[data-question-id="${QUESTION}"]`);
  await expect(row).toBeVisible();
  const proposal = row.locator('[data-testid="inbox-proposal"]');
  await expect(proposal.locator('[data-testid="inbox-proposal-actor"]')).toHaveText("agent:operator-on-duty");
  await expect(proposal.locator('[data-testid="inbox-proposal-answer"]')).toHaveText("retry");
  await expect(proposal.locator('[data-testid="inbox-proposal-evidence"]')).toContainText("pytest -k x");

  const kpis = page.locator('[data-testid="operator-duty-kpis"]').first();
  await expect(kpis.locator('[data-kpi-id="auto_answer_agreement.3b"]')).toHaveAttribute("data-status", "ok");
  await expect(kpis.locator('[data-kpi-id="auto_answer_agreement.3d"]')).toHaveAttribute("data-status", "deviating");
  await expect(kpis.locator('[data-kpi-id="auto_answers_per_day"]')).toBeVisible();
  await step(page, null, "operator-on-duty-proposal", { description: "proposal, actor, evidence and KPIs" });
});
