import fs from "node:fs";
import path from "node:path";
import { expect, type Page, type Route } from "@playwright/test";
import { test } from "./console-guard.js";
import { openView, readPorts } from "./helpers.js";

/**
 * Timeline → Agents pipeline content (WID-092, CON-082): the app-bar chip
 * (WID-091) navigates to the Agents timeline, where a header strip above the
 * lanes shows the state line first, then busy/total slots per
 * role, and a collapsible side panel shows the pool accounts and the stand.
 * The pipeline tools answer fixed data so the figures are exact; a 1440×900
 * screenshot of the view is saved and attached to the report.
 *
 * @implements WID-092
 * @implements CON-082
 */

type Json = Record<string, unknown>;

const FUTURE = new Date(Date.now() + 3 * 3600_000).toISOString();
const AGENTS = [
  { role: "coder", busy: 1, total: 2, model: "claude-sonnet-5-5", account_id: "acc-a" },
  { role: "tester", busy: 0, total: 1, model: "claude-haiku-4-5", account_id: "acc-b" },
];
const POOL = [
  { account_id: "acc-a", five_hour_utilization: 0.42, seven_day_utilization: 0.1 },
  { account_id: "acc-b", five_hour_utilization: 0.9, seven_day_utilization: 0.75, disabled_until: FUTURE },
];
const STAND = { serving: "blue", revision: "rev-abc123", deployed_at: "2026-10-01T10:00:00Z", stale: false };

async function mockPipeline(page: Page, failing: string[] = []): Promise<void> {
  const answers: Record<string, Json> = {
    registry_get: { agents: AGENTS, memory_backend: "local" },
    pool_records_get: { records: POOL },
    projection_get: { state: STAND },
    pipeline_status: {
      engine_running: true,
      roles: { coder: "working", tester: "working" },
      pool_parked: true,
      roles_without_account: [],
      stand_stale: false,
    },
  };
  await page.route("**/mcp", async (route: Route) => {
    let body: { id?: number; params?: { name?: string } } | undefined;
    try {
      body = route.request().postDataJSON();
    } catch {
      body = undefined;
    }
    const name = body?.params?.name;
    if (name && failing.includes(name)) {
      await route.abort();
      return;
    }
    const answer = name ? answers[name] : undefined;
    if (!answer) {
      await route.continue();
      return;
    }
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ jsonrpc: "2.0", id: body!.id, result: { content: [{ type: "text", text: JSON.stringify(answer) }] } }),
    });
  });
}

const chip = (page: Page) => page.locator('[data-spec-id="WID-091"]');
const strip = (page: Page) => page.locator('[data-spec-id="WID-092"]');
// The side panel is WID-157; CON-082 is only its show/hide toggle button.
const side = (page: Page) => page.locator('[data-spec-id="WID-157"]');
// REQ-190: a problem chip opens its reason in place; the reason's link goes to Timeline → Agents.
const reason = (page: Page) => page.getByTestId("pipeline-reason");

test("chip click lands on Timeline → Agents with the styled strip and pool/stand panel @agents-header-strip", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await mockPipeline(page);
  await openView(page, "board");
  await expect(chip(page)).toHaveAttribute("data-state", "attention");

  await chip(page).click();
  await expect(reason(page)).toContainText("The account pool is parked.");
  await reason(page).getByRole("link").click();
  // The reason link goes to the address the shell registers for the Agents view (id `timeline`, its time × media cell).
  await expect(page).toHaveURL(/view=timeline/);
  await expect(page).toHaveURL(/media=dynamic/);
  await expect(page.getByTestId("axis-view-timeline")).toHaveAttribute("aria-selected", "true");

  // Strip above the lanes: state line first, then one row per role.
  await expect(strip(page)).toBeVisible();
  await expect(strip(page).getByTestId("agents-pipeline-state")).toHaveText("Pipeline attention — The account pool is parked. Free or add an account with `agents slots`.");
  const roles = strip(page).getByTestId("pipeline-role-row");
  await expect(roles).toHaveCount(2);
  await expect(roles.nth(0)).toHaveText("coder: 1/2 slots");
  await expect(roles.nth(1)).toHaveText("tester: 0/1 slots");
  // SCR-010 is also on the outer timeline screen; the lanes are the inner .timeline-screen.
  const lanes = page.locator('.timeline-screen[data-spec-id="SCR-010"]');
  const stripBox = await strip(page).boundingBox();
  const lanesBox = await lanes.boundingBox();
  expect(stripBox!.y + stripBox!.height).toBeLessThanOrEqual(lanesBox!.y + 1);

  await expect(side(page)).toHaveCount(0);
  await page.getByRole("button", { name: "Show pool & stand", exact: true }).click();

  // Side panel beside the lanes: pool rows and the stand block.
  await expect(side(page)).toBeVisible();
  const pool = side(page).getByTestId("pipeline-pool-row");
  await expect(pool).toHaveCount(2);
  await expect(pool.nth(0)).toContainText("42%");
  await expect(pool.nth(0)).toContainText("10%");
  await expect(pool.nth(1)).toContainText("90%");
  await expect(pool.nth(1)).toContainText("75%");
  await expect(side(page).getByTestId("pipeline-stand")).toContainText("rev-abc123");
  // Opening the panel narrows the lanes, so measure them again.
  const sideBox = await side(page).boundingBox();
  const narrowedLanes = await lanes.boundingBox();
  expect(sideBox!.x).toBeGreaterThanOrEqual(narrowedLanes!.x + narrowedLanes!.width - 1);

  await expect(page.getByRole("dialog")).toHaveCount(0);
  await expect(page.getByText("Loading…")).toHaveCount(0);
  await expect(page.getByRole("button", { name: /^(start|stop|restart)/i })).toHaveCount(0);

  const info = test.info();
  const file = path.join(info.outputDir, "agents-header-strip-1440x900.png");
  await fs.promises.mkdir(info.outputDir, { recursive: true });
  await page.screenshot({ path: file });
  await info.attach("agents-header-strip-1440x900", { path: file, contentType: "image/png" });
});

test("Enter on the chip lands on Timeline → Agents @agents-header-strip", async ({ page }) => {
  await mockPipeline(page);
  await openView(page, "board");
  await chip(page).focus();
  await page.keyboard.press("Enter");
  await expect(reason(page)).toBeVisible();
  await reason(page).getByRole("link").focus();
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(/view=timeline/);
  await expect(strip(page)).toBeVisible();
  await expect(page.getByRole("dialog")).toHaveCount(0);
});

test("a failed pool read shows its error row while the stand still renders @agents-header-strip", async ({ page }) => {
  await mockPipeline(page, ["pool_records_get"]);
  await openView(page, "board");
  await chip(page).click();
  await reason(page).getByRole("link").click();
  await page.getByRole("button", { name: "Show pool & stand", exact: true }).click();
  await expect(side(page).getByTestId("pipeline-pool-error")).toBeVisible();
  await expect(side(page).getByTestId("pipeline-stand")).toContainText("rev-abc123");
  await expect(strip(page).getByTestId("pipeline-role-row")).toHaveCount(2);
});

/**
 * A model reported for every role never shows in the header role rows, also
 * with the pool and stand panel open.
 *
 * @implements WID-161
 */
test("the opened pool and stand panel leaves role rows with role and slots and no model name @agents-header-no-model", async ({ page }) => {
  const consoleErrors: string[] = [];
  page.on("console", (msg) => {
    if (msg.type() === "error") consoleErrors.push(msg.text());
  });
  await page.setViewportSize({ width: 1440, height: 900 });
  await mockPipeline(page);
  const ports = readPorts();
  await page.addInitScript(`window.__SPEC_EDITOR_MCP_PORT__=${ports.mcpPort};`);
  await page.goto(`${ports.baseUrl}?time=design&media=dynamic&view=timeline`, { waitUntil: "load", timeout: 90_000 });

  const roles = strip(page).locator('[data-spec-id="WID-161"]').getByTestId("pipeline-role-row");
  await expect(roles).toHaveCount(AGENTS.length);
  await expect(side(page)).toHaveCount(0);
  await page.getByRole("button", { name: "Show pool & stand", exact: true }).click();
  await expect(side(page)).toBeVisible();
  await expect(side(page).getByTestId("pipeline-pool-row")).toHaveCount(POOL.length);
  await expect(side(page).getByTestId("pipeline-stand")).toContainText(String(STAND.revision));

  // Exact row texts: role and slots only, so no model id or display name fits.
  await expect(roles).toHaveText(["coder: 1/2 slots", "tester: 0/1 slots"]);
  for (const { model } of AGENTS) await expect(strip(page)).not.toContainText(String(model));
  await expect(page.locator('.error-state, [role="alert"]:not(#__next-route-announcer__), .toast-error, [data-testid="error-toast"]')).toHaveCount(0);
  await expect(strip(page).locator('[data-spec-id="WID-161"]')).toHaveScreenshot("agents-header-role-rows.png");

  const info = test.info();
  const file = path.join(info.outputDir, "agents-header-no-model-1440x900.png");
  await fs.promises.mkdir(info.outputDir, { recursive: true });
  await page.screenshot({ path: file });
  await info.attach("agents-header-no-model-1440x900", { path: file, contentType: "image/png" });
  expect(consoleErrors, "no console error").toEqual([]);
});
