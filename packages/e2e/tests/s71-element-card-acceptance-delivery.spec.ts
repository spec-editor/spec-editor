import { expect, type Page, type Route } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl, step } from "./helpers.js";

/**
 * S71 — Acceptance and Delivery of the design × text element card on a
 * requirement with criteria and a plan: each criterion row has a result
 * badge with its time, a row click opens the criterion in the right panel,
 * the task strip marks done, claimed and pending, and the Inbox link opens
 * the Inbox.
 *
 * @implements CON-096
 */
const CARD = {
  title: "Requirement fixture",
  status: "reviewed",
  element_type: "requirement",
  content: "Fixture requirement with criteria and a plan.",
  attributes: {},
  acceptance: [
    { id: "AC-1", kind: "deterministic", expected: "Run exits 0\nand prints a summary", command: "pytest -q" },
    { id: "AC-2", kind: "judge", expected: "The card shows every row" },
    { id: "AC-3", kind: "judge", expected: "Never verified yet" },
  ],
  relationships: {},
  own: {
    plan: { plan_id: "PLAN-MOD-1-0a1b2c3d", status: "in_progress" },
    tasks: [
      { task_id: "PLAN-MOD-1-0a1b2c3d::T1", number: "T1", goal: "Render acceptance rows", status: "done", run_id: "PLAN-MOD-1-0a1b2c3d::T1", fix_rounds: 1 },
      { task_id: "PLAN-MOD-1-0a1b2c3d::T2", number: "T2", goal: "Render the task strip", status: "claimed", run_id: "PLAN-MOD-1-0a1b2c3d::T2" },
      { task_id: "PLAN-MOD-1-0a1b2c3d::T3", number: "T3", goal: "Link the Inbox", status: "pending" },
    ],
    verify: [
      { criterion: "AC-1", result: "passed", ts: "2026-10-12T10:00:00Z", run_id: "tester-aaa111" },
      { criterion: "AC-2", result: "failed", ts: "2026-10-12T11:30:00Z", run_id: "tester-bbb222" },
    ],
    deploy: null,
    open_questions: 2,
  },
};

async function mockCard(page: Page) {
  await page.route("**/mcp", async (route: Route) => {
    let body: { id?: number; params?: { name?: string } } | undefined;
    try {
      body = route.request().postDataJSON();
    } catch {
      body = undefined;
    }
    if (body?.params?.name !== "load_card") return route.continue();
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        jsonrpc: "2.0",
        id: body.id,
        result: { content: [{ type: "text", text: JSON.stringify(CARD) }] },
      }),
    });
  });
}

test("S71 element card acceptance rows and delivery strip @element-card-acceptance-delivery", async ({ page }) => {
  await mockCard(page);
  await openElementViewByUrl(page, { elementId: "MOD-1", time: "design", media: "text", viewTestId: "element-design-text" });

  const rows = page.getByTestId("design-acceptance").getByTestId("design-ac-row");
  await expect(rows).toHaveCount(3);
  for (const [i, [badge, ts]] of [["pass", "2026-10-12T10:00:00Z"], ["fail", "2026-10-12T11:30:00Z"]].entries()) {
    await expect(rows.nth(i).getByTestId("design-ac-result")).toHaveText(badge);
    await expect(rows.nth(i).getByTestId("design-ac-result-time")).toHaveAttribute("datetime", ts);
  }
  await expect(rows.nth(2).getByTestId("design-ac-result")).toHaveText("never run");
  await expect(rows.nth(2).getByTestId("design-ac-result-time")).toHaveCount(0);

  // A row click opens the full criterion in the right panel.
  await expect(page.getByTestId("design-criterion-panel")).toHaveCount(0);
  await rows.nth(0).getByTestId("design-ac-expected").click();
  const panel = page.locator('.view-card-slot [data-testid="design-criterion-panel"]');
  await expect(panel.getByTestId("design-criterion-id")).toHaveText("AC-1");
  await expect(panel.getByTestId("design-criterion-expected")).toHaveText("Run exits 0\nand prints a summary");
  await expect(panel.getByTestId("design-criterion-command")).toHaveText("pytest -q");

  const delivery = page.getByTestId("design-delivery");
  await expect(delivery.getByTestId("design-plan-chip")).toHaveText("PLAN-MOD-1-0a1b2c3d");
  const tasks = delivery.getByTestId("design-task-strip").getByTestId("design-task");
  await expect(tasks).toHaveCount(3);
  expect(await tasks.evaluateAll((els) => els.map((e) => e.getAttribute("data-state")))).toEqual(["done", "claimed", "pending"]);
  await expect(tasks.nth(0).getByTestId("design-task-number")).toHaveText("T1");
  await expect(tasks.nth(0).getByTestId("design-task-goal")).toHaveText("Render acceptance rows");
  await step(page, null, "element-card-acceptance-delivery");

  const inbox = delivery.getByTestId("design-inbox-link");
  await expect(inbox).toHaveText("2 open questions → Inbox");
  await inbox.click();
  await expect(page.getByTestId("view-inbox")).toBeVisible();
});
