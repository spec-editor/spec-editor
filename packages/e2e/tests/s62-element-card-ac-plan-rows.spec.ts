import { expect, type Page, type Route } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl, step } from "./helpers.js";

/**
 * S62 — rows of the design × text element card: each acceptance criterion
 * with id, kind, one-line expectation and a last-result badge linking to its
 * run; the plan id as a chip with its status; each task with number, goal
 * line, status, run link and FIX count; the awaited deploy with host and
 * revision, or one catalog line when there is none. Screenshots at 1440×900
 * and 1920×1080, light and dark.
 *
 * @implements CON-096
 * @implements WID-079
 */
const SIZES = [
  { width: 1440, height: 900 },
  { width: 1920, height: 1080 },
];

const CARD = {
  title: "Card rows fixture",
  status: "reviewed",
  content: "Fixture element with criteria, a plan and an awaited deploy.",
  attributes: {},
  acceptance: [
    { id: "AC-1", kind: "deterministic", expected: "Run exits 0\nand prints a summary", command: "pytest -q" },
    { id: "AC-2", kind: "judge", expected: "The card shows every row" },
    { id: "AC-3", kind: "judge", expected: "The vision check confirms the layout" },
  ],
  relationships: {},
  own: {
    plan: { plan_id: "PLAN-MOD-1-0a1b2c3d", status: "in_progress" },
    tasks: [
      { task_id: "PLAN-MOD-1-0a1b2c3d::T1", number: "T1", goal: "Render acceptance rows", status: "done", run_id: "PLAN-MOD-1-0a1b2c3d::T1", fix_rounds: 2 },
      { task_id: "PLAN-MOD-1-0a1b2c3d::T2", number: "T2", goal: "Render task rows", status: "failed", run_id: "PLAN-MOD-1-0a1b2c3d::T2", fix_rounds: 0 },
      { task_id: "devops-5a46eede0eac", number: null, role: "devops", status: "done", run_id: "devops-5a46eede0eac" },
    ],
    verify: [
      { criterion: "AC-1", result: "passed", run_id: "tester-aaa111" },
      { criterion: "AC-2", result: "failed", run_id: "tester-bbb222" },
      { criterion: "AC-3", result: "unverifiable", run_id: "tester-ccc333" },
    ],
    deploy: { state: "awaiting", host: "HOST-local", revision: 3 },
  },
};

async function mockCard(page: Page, card: unknown) {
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
        result: { content: [{ type: "text", text: JSON.stringify(card) }] },
      }),
    });
  });
}

const openCard = (page: Page) =>
  openElementViewByUrl(page, { elementId: "MOD-1", time: "design", media: "text", viewTestId: "element-design-text" });

for (const scheme of ["light", "dark"] as const) {
  for (const size of SIZES) {
    test(`S62 element card rows ${scheme} ${size.width}x${size.height} @element-card-ac-plan-rows`, async ({ page }) => {
      await page.setViewportSize(size);
      await page.emulateMedia({ colorScheme: scheme });
      await mockCard(page, CARD);
      await openCard(page);

      const acRows = page.getByTestId("design-acceptance").getByTestId("design-ac-row");
      await expect(acRows).toHaveCount(3);
      const expected = [
        ["AC-1", "deterministic", "Run exits 0", "pass", "tester-aaa111"],
        ["AC-2", "judge", "The card shows every row", "fail", "tester-bbb222"],
        ["AC-3", "judge", "The vision check confirms the layout", "unverifiable", "tester-ccc333"],
      ];
      for (const [i, [id, kind, line, badge, run]] of expected.entries()) {
        const row = acRows.nth(i);
        await expect(row.getByTestId("design-ac-id")).toHaveText(id);
        await expect(row.getByTestId("design-ac-kind")).toHaveText(kind);
        await expect(row.getByTestId("design-ac-expected")).toHaveText(line);
        const result = row.getByTestId("design-ac-result");
        await expect(result).toHaveText(badge);
        await expect(result).toHaveAttribute("href", new RegExp(`${run}$`));
      }

      const plan = page.getByTestId("design-plan");
      await expect(plan.getByTestId("design-plan-chip")).toHaveText("PLAN-MOD-1-0a1b2c3d");
      await expect(plan.getByTestId("design-plan-status")).toHaveText("in_progress");
      const tasks = plan.getByTestId("design-task");
      await expect(tasks).toHaveCount(3);
      for (const [i, [number, goal, status]] of [["T1", "Render acceptance rows", "done"], ["T2", "Render task rows", "failed"]].entries()) {
        const row = tasks.nth(i);
        await expect(row.getByTestId("design-task-number")).toHaveText(number);
        await expect(row.getByTestId("design-task-goal")).toHaveText(goal);
        await expect(row.getByTestId("design-task-status")).toHaveText(status);
        await expect(row.getByTestId("design-task-run")).toHaveAttribute("href", new RegExp(`${number}$`));
      }
      await expect(tasks.nth(0).getByTestId("design-task-fix")).toContainText("2");
      await expect(tasks.nth(1).getByTestId("design-task-fix")).toHaveCount(0);
      // A queue id is never the only text of a task row.
      for (const text of await tasks.allInnerTexts()) {
        expect(text).not.toMatch(/^\s*[\w-]+-[0-9a-f]{12}\s*:?\s*\w*\s*$/);
        expect(text).not.toContain("devops-5a46eede0eac");
      }
      await expect(tasks.nth(2).getByTestId("design-task-goal")).toHaveText("devops");
      await expect(tasks.nth(2).getByTestId("design-task-run")).toHaveAttribute("href", /devops-5a46eede0eac$/);

      const deploy = page.getByTestId("design-deploy");
      await expect(deploy.getByTestId("design-deploy-host")).toHaveText("HOST-local");
      await expect(deploy.getByTestId("design-deploy-revision")).toContainText("3");

      await step(page, null, `element-card-ac-plan-rows-${scheme}-${size.width}x${size.height}`);
    });

    test(`S62 element card without awaited deploy ${scheme} ${size.width}x${size.height} @element-card-ac-plan-rows`, async ({ page }) => {
      await page.setViewportSize(size);
      await page.emulateMedia({ colorScheme: scheme });
      await mockCard(page, { ...CARD, own: { ...CARD.own, deploy: null } });
      await openCard(page);

      const deploy = page.getByTestId("design-deploy");
      if (await deploy.count()) {
        await expect(deploy.getByTestId("design-empty")).toHaveText("No deploy awaited");
        expect(await deploy.innerText()).not.toMatch(/^\s*[—-]\s*$/m);
      }
      await step(page, null, `element-card-no-deploy-${scheme}-${size.width}x${size.height}`);
    });
  }
}
