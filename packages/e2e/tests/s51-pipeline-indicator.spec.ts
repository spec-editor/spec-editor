import fs from "node:fs";
import path from "node:path";
import { expect, type Page, type Route } from "@playwright/test";
import { test } from "./console-guard.js";
import { OSS_ELEMENT_VIEW_AXES, openElementViewByUrl, openView } from "./helpers.js";

/**
 * S51 — Pipeline status indicator (WID-091); its click leads to the Agents header strip (WID-092).
 *
 * Axis cells run against the fixture project as it is; the three states and
 * the strip contents answer the three pipeline tools with fixed data so the
 * expected figures are exact. Header screenshots are saved into the
 * test's output folder and attached to the report.
 *
 * @implements WID-091
 * @implements WID-092
 */

type Json = Record<string, unknown>;

const FUTURE = new Date(Date.now() + 3 * 3600_000).toISOString();
const HEALTHY_AGENTS = [
  { role: "coder", running: true, busy: 1, total: 2, tasks: [{ id: "TASK-1" }], model: "claude-sonnet-5-5", account_id: "acc-a" },
  { role: "tester", running: true, busy: 0, total: 1, tasks: [], model: "claude-haiku-4-5", account_id: "acc-b" },
];
const POOL = [
  { account_id: "acc-a", five_hour_utilization: 0.42, seven_day_utilization: 0.1 },
  { account_id: "acc-b", five_hour_utilization: 0.9, seven_day_utilization: 0.75, disabled_until: FUTURE },
];
const STAND = { serving: "blue", revision: "rev-abc123", deployed_at: "2026-10-01T10:00:00Z", stale: false };

async function mockPipeline(page: Page, data: { agents: Json[]; records: Json[]; stand: Json }, statusExtra: Json = {}): Promise<void> {
  const answers: Record<string, Json> = {
    agent_health: { agents: data.agents },
    // The Agents strip reads its role rows from registry_get(timeline).
    registry_get: { agents: data.agents },
    pool_records_get: { records: data.records },
    economy_get: { stand: data.stand },
    pipeline_status: {
      engine_running: data.agents.some((a) => a.running === true),
      roles: Object.fromEntries(data.agents.map((a) => [a.role, a.running === true ? "working" : "stopped"])),
      pool_parked: data.records.some((r) => !!r.disabled_until && Date.parse(String(r.disabled_until)) > Date.now()),
      roles_without_account: data.agents.filter((a) => !a.account_id).map((a) => a.role),
      stand_stale: data.stand.stale === true,
      ...statusExtra,
    },
  };
  await page.route("**/mcp", async (route: Route) => {
    let body: { id?: number; params?: { name?: string } } | undefined;
    try {
      body = route.request().postDataJSON();
    } catch {
      body = undefined;
    }
    const answer = body?.params?.name ? answers[body.params.name] : undefined;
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

async function shot(page: Page, target: ReturnType<Page["locator"]>, name: string): Promise<void> {
  const info = test.info();
  const file = path.join(info.outputDir, `${name}.png`);
  await fs.promises.mkdir(info.outputDir, { recursive: true });
  await target.screenshot({ path: file });
  await info.attach(name, { path: file, contentType: "image/png" });
}

const indicator = (page: Page) => page.locator('[data-spec-id="WID-091"]');
const strip = (page: Page) => page.locator('[data-spec-id="WID-092"]');

for (const cell of OSS_ELEMENT_VIEW_AXES) {
  test(`S51 indicator is visible on ${cell.time} x ${cell.media} @pipeline-indicator`, async ({ page }) => {
    await openElementViewByUrl(page, { elementId: "WID-091", time: cell.time, media: cell.media, viewTestId: cell.viewTestId });
    // REQ-176: a view hosting its own toolbar (Atlas, design x image) keeps the chip behind "More controls".
    if (!(await indicator(page).isVisible())) await page.getByRole("button", { name: "More controls" }).click();
    await expect(indicator(page)).toBeVisible();
    await expect(indicator(page)).toHaveAttribute("data-state", /^(pending|stopped|attention|normal)$/);
    await expect(indicator(page)).not.toHaveText("");
  });
}

test("S51 indicator is visible with no element selected @pipeline-indicator", async ({ page }) => {
  await openView(page, "board");
  await expect(indicator(page)).toBeVisible();
});

const STATES: Array<{ state: string; label: string; agents: Json[]; records: Json[]; stand: Json }> = [
  { state: "stopped", label: "Pipeline stopped", agents: [{ role: "coder", running: false, busy: 0, total: 1, account_id: "acc-a" }], records: [], stand: STAND },
  { state: "attention", label: "Pipeline attention", agents: HEALTHY_AGENTS, records: POOL, stand: STAND },
  { state: "normal", label: "Pipeline running", agents: HEALTHY_AGENTS, records: [POOL[0]], stand: STAND },
];

for (const s of STATES) {
  test(`S51 indicator shows the ${s.state} state @pipeline-indicator`, async ({ page }) => {
    await mockPipeline(page, s);
    await openView(page, "board");
    await expect(indicator(page)).toHaveAttribute("data-state", s.state);
    await expect(indicator(page)).toHaveText(s.label);
    await shot(page, indicator(page), `header-indicator-${s.state}`);
  });
}

test("S51 a running engine stays normal when an idle role has no account @pipeline-indicator", async ({ page }) => {
  await mockPipeline(page, { agents: [{ ...HEALTHY_AGENTS[0], account_id: null }], records: [POOL[0]], stand: STAND });
  await openView(page, "board");
  await expect(indicator(page)).toHaveAttribute("data-state", "normal");
});

test("S51 attention when the stand is stale @pipeline-indicator", async ({ page }) => {
  await mockPipeline(page, { agents: HEALTHY_AGENTS, records: [POOL[0]], stand: { ...STAND, stale: true } });
  await openView(page, "board");
  await expect(indicator(page)).toHaveAttribute("data-state", "attention");
});

test("S51 pending state while data is loading @pipeline-indicator", async ({ page }) => {
  await page.route("**/mcp", async (route: Route) => {
    let name: string | undefined;
    try {
      name = route.request().postDataJSON()?.params?.name;
    } catch {
      name = undefined;
    }
    if (name === "pipeline_status") {
      await new Promise((r) => setTimeout(r, 3000));
    }
    await route.continue();
  });
  await openView(page, "board");
  await expect(indicator(page)).toHaveAttribute("data-state", "pending");
});

test("S51 chip click lands on Timeline → Agents with the strip @pipeline-indicator", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await mockPipeline(page, { agents: HEALTHY_AGENTS, records: POOL, stand: STAND });
  await openView(page, "board");
  await expect(indicator(page)).toHaveAttribute("data-state", "attention");

  await indicator(page).click();
  await expect(page.getByTestId("pipeline-reason")).toContainText("The account pool is parked.");
  await page.getByTestId("pipeline-reason").getByRole("link").click();
  await expect(page).toHaveURL(/media=dynamic/);
  await expect(page).toHaveURL(/view=timeline/);
  await expect(page.getByTestId("axis-view-timeline")).toHaveAttribute("aria-selected", "true");
  await expect(strip(page)).toBeVisible();
  await expect(page.getByTestId("agents-pipeline-state")).toContainText("Pipeline attention");
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await page.screenshot({ path: path.join(test.info().outputDir, "timeline-agents-strip-1440x900.png") });
  await test.info().attach("timeline-agents-strip-1440x900", { path: path.join(test.info().outputDir, "timeline-agents-strip-1440x900.png"), contentType: "image/png" });
});

test("S51 running engine shows normal, never stopped, and the Agents strip lists its roles @pipeline-indicator", async ({ page }) => {
  await mockPipeline(page, { agents: HEALTHY_AGENTS, records: [POOL[0]], stand: STAND });
  await openView(page, "board");
  await expect(indicator(page)).toHaveAttribute("data-state", "normal");
  await expect(indicator(page)).not.toHaveText(/stopped/i);
  await shot(page, page.locator('[data-spec-id="WID-091"]'), "header-indicator-running-engine");
  await indicator(page).click();
  await expect(strip(page).locator('[data-testid="pipeline-role-row"]')).toHaveCount(HEALTHY_AGENTS.length);
});

// @implements COM-933 — the server restarts on the promoted revision; the chip says so and the engine is still not «stopped».
test("S51 restarting state names the new revision after a blue promotion @pipeline-indicator", async ({ page }) => {
  await mockPipeline(page, { agents: HEALTHY_AGENTS, records: [POOL[0]], stand: STAND }, { restarting_to: "rev-def456" });
  await openView(page, "board");
  await expect(indicator(page)).toHaveAttribute("data-state", "restarting");
  await expect(indicator(page)).toHaveText("restarting to rev-def456");
  await expect(indicator(page)).not.toHaveText(/stopped/i);
  await shot(page, indicator(page), "header-indicator-restarting");
});
