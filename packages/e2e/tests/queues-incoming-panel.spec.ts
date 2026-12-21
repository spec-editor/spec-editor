import { expect, type Page, type Route } from "@playwright/test";
import { test } from "./console-guard.js";
import { openView } from "./helpers.js";

/**
 * Visual regression and navigation check for QueuesIncomingPanel (WID-171):
 * verifies opening the Queues & Incoming panel from Delivery, Agents, and Run
 * navigation, checks that RoleQueuesTable (CON-217) and
 * IncomingBacklogBreakdown (CON-218) render side by side without overlap and
 * with no console error or error toast, and compares the rendered panel against
 * its reference screenshot.
 *
 * @implements WID-171
 * @implements WID-171.render_queues_incoming_panel
 */

type Json = Record<string, unknown>;

const SAMPLE_AGENTS_STATUS: Json = {
  status: "ok",
  agents: {
    roles: [
      {
        role: "analysis-coordinator",
        state: "running",
        slots_busy: 1,
        slots_total: 2,
        in_progress: ["SRC-501"],
        queued: ["SRC-502"],
        waits_for_plan: [],
        paused: [],
        dead_runs: [],
      },
      {
        role: "delivery-coordinator",
        state: "running",
        slots_busy: 1,
        slots_total: 1,
        in_progress: ["PLAN-WID-171"],
        queued: [],
        waits_for_plan: [{ task_id: "PLAN-NEXT::T1", plan_id: "PLAN-WID-171", minutes: 3 }],
        paused: [],
        dead_runs: [],
      },
      {
        role: "coding",
        state: "running",
        slots_busy: 2,
        slots_total: 3,
        in_progress: ["PLAN-WID-171::T1", "PLAN-WID-171::T2"],
        queued: ["PLAN-WID-171::T3"],
        waits_for_plan: [],
        paused: [{ task_id: "PLAN-PAUSED::T1", actor: "operator" }],
        dead_runs: [],
      },
      {
        role: "devops",
        state: "stopped",
        slots_busy: 0,
        slots_total: 1,
        in_progress: [],
        queued: [],
        waits_for_plan: [],
        paused: [],
        dead_runs: [],
      },
      {
        role: "tester",
        state: "running",
        slots_busy: 1,
        slots_total: 2,
        in_progress: ["VERIFY-WID-171"],
        queued: [],
        waits_for_plan: [],
        paused: [],
        dead_runs: [{ task_id: "VERIFY-STALE-1", heartbeat_age_seconds: 900 }],
      },
      {
        role: "reengineer",
        state: "stopped",
        slots_busy: 0,
        slots_total: 1,
        in_progress: [],
        queued: [],
        waits_for_plan: [],
        paused: [],
        dead_runs: [],
      },
    ],
  },
};

const SAMPLE_ELEMENTS = [
  {
    id: "SRC-101",
    aspect: "sources",
    element_type: "source",
    title: "Add unified operator queues panel",
    status: "draft",
    parent: null,
    children: [],
    relationships: {},
    derived_from: [],
    covered_by: [],
    tags: [],
  },
  {
    id: "SRC-201",
    aspect: "sources",
    element_type: "source",
    title: "Unified queues panel (part SRC-201)",
    status: "draft",
    parent: "SRC-200",
    children: [],
    relationships: {},
    derived_from: ["SRC-200"],
    covered_by: [],
    tags: [],
  },
  {
    id: "SRC-BUG-301",
    aspect: "sources",
    element_type: "source",
    title: "Fix stale counter refresh on delivery card",
    status: "draft",
    parent: null,
    children: [],
    relationships: {},
    derived_from: [],
    covered_by: [],
    tags: [],
  },
  {
    id: "SRC-401",
    aspect: "sources",
    element_type: "source",
    title: "COM-1001: src/sample/module.py",
    status: "draft",
    parent: null,
    children: [],
    relationships: {},
    derived_from: [],
    covered_by: [],
    tags: [],
  },
];

const SAMPLE_ATTRIBUTES: Record<string, Record<string, unknown>> = {
  "SRC-101": { author_kind: "human", owner_approved: true },
  "SRC-201": { author_kind: "human", owner_approved: false },
  "SRC-BUG-301": { author_kind: "human", owner_approved: true },
  "SRC-401": { author_kind: "audit", detected_by: "idle_audit", owner_approved: false },
};

async function mockQueuesIncomingMcp(page: Page): Promise<void> {
  await page.route("**/api/funnel/ui-view", (route) => route.fulfill({ status: 204 }));
  await page.route("**/mcp", async (route: Route) => {
    let body: { id?: number; params?: { name?: string; arguments?: Record<string, unknown> } } | undefined;
    try {
      body = route.request().postDataJSON();
    } catch {
      body = undefined;
    }
    const name = body?.params?.name;
    const args = body?.params?.arguments;
    let answer: Json | undefined;

    if (name === "spec_editor_system" && args?.command === "agents_status_read") {
      answer = SAMPLE_AGENTS_STATUS;
    } else if (name === "list_all_elements") {
      answer = { elements: SAMPLE_ELEMENTS };
    } else if (name === "element_attributes") {
      answer = { attributes: SAMPLE_ATTRIBUTES };
    } else if (name === "inbox") {
      answer = { incoming: [], questions: [], open_count: 0, open_count_owner: 0 };
    }

    if (!answer) {
      await route.continue();
      return;
    }
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        jsonrpc: "2.0",
        id: body!.id,
        result: { content: [{ type: "text", text: JSON.stringify(answer) }] },
      }),
    });
  });
}

// @implements WID-171
// @implements WID-171.render_queues_incoming_panel
test("@queues-incoming-screenshot", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });

  const consoleErrors: string[] = [];
  page.on("console", (msg) => {
    if (msg.type() === "error") {
      consoleErrors.push(msg.text());
    }
  });

  await mockQueuesIncomingMcp(page);

  // 1. Open Delivery view and navigate to Queues & Incoming from Delivery navigation.
  await openView(page, "board");
  const deliveryOpenBtn = page.getByTestId("delivery-open-queues-incoming");
  await expect(deliveryOpenBtn).toBeVisible();
  await deliveryOpenBtn.click();

  const panel = page.locator('[data-spec-id="WID-171"][data-testid="view-queues-incoming"]');
  await expect(panel).toBeVisible();
  await expect(page).toHaveURL(/view=queues-incoming/);

  // 2. Navigate to Agents and back to Queues & Incoming from Agents navigation.
  await page.getByTestId("queues-nav-agents").click();
  await expect(page).toHaveURL(/view=timeline/);
  const agentsOpenBtn = page.getByTestId("agents-open-queues-incoming");
  await expect(agentsOpenBtn).toBeVisible();
  await agentsOpenBtn.click();

  await expect(panel).toBeVisible();
  await expect(page).toHaveURL(/view=queues-incoming/);

  // 3. Navigate to Run Events and back to Queues & Incoming from Run navigation (AxisMatrix).
  await page.getByTestId("queues-nav-run").click();
  await expect(page).toHaveURL(/view=run-events/);
  const runQueuesTile = page.getByTestId("axis-view-queues-incoming");
  await expect(runQueuesTile).toBeVisible();
  await runQueuesTile.click();

  await expect(panel).toBeVisible();
  await expect(page).toHaveURL(/view=queues-incoming/);

  // 4. Verify Role Queues (CON-217) and Incoming Backlog (CON-218) render side by side with data.
  const roleTable = panel.locator('[data-spec-id="CON-217"][data-testid="role-queues-table"]');
  const incomingPanel = panel.locator('[data-spec-id="CON-218"][data-testid="incoming-backlog-breakdown"]');
  await expect(roleTable).toBeVisible();
  await expect(incomingPanel).toBeVisible();
  await expect(roleTable.getByTestId("role-queue-row-coding")).toBeVisible();
  await expect(incomingPanel.getByTestId("incoming-backlog-total")).toContainText("4 draft");

  const leftBox = await roleTable.boundingBox();
  const rightBox = await incomingPanel.boundingBox();
  expect(leftBox).not.toBeNull();
  expect(rightBox).not.toBeNull();
  expect(leftBox!.width).toBeGreaterThan(200);
  expect(rightBox!.width).toBeGreaterThan(200);
  // Side-by-side without horizontal overlap and aligned on the same row.
  expect(leftBox!.x + leftBox!.width).toBeLessThanOrEqual(rightBox!.x + 1);
  expect(Math.abs(leftBox!.y - rightBox!.y)).toBeLessThan(40);

  // 5. Verify no console errors and no error toast or error banner.
  await expect(
    page.locator('main [role="alert"], [role="alert"]:not(#__next-route-announcer__), .error-banner, .toast-error'),
  ).toHaveCount(0);
  expect(consoleErrors, "no console errors while opening Queues & Incoming").toEqual([]);

  // 6. Visual regression check against the reference screenshot.
  await page.mouse.move(2, 2);
  await expect(panel).toHaveScreenshot("queues-incoming-panel.png", {
    maxDiffPixelRatio: 0.02,
  });
});
