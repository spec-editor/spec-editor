import { expect, type Page, type Route } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl, readPorts } from "./helpers.js";

/**
 * Empty and failed panels say what to do (SRC-BUG-1430): Profiler and
 * Interaction first fail, show a hint with Retry, and Retry reloads the
 * panel's data into its empty-state hint; the Inbox detail pane opens beside
 * the list. The failing tools are stubbed at `/mcp` and fail only until Retry.
 *
 * @implements REQ-406
 */
const el = (id: string, element_type: string, aspect: string, extra: Record<string, unknown> = {}) => ({
  id,
  title: id,
  aspect,
  element_type,
  children: [],
  ...extra,
});
const ELEMENTS = [
  el("DSC-029", "scenario", "user_scenarios", { children: ["STP-A", "STP-B"] }),
  el("STP-A", "step", "user_scenarios", { relationships: { interacts_with: [{ target: "UI-A" }], next_step: [{ target: "STP-B" }] } }),
  el("STP-B", "step", "user_scenarios", { relationships: { interacts_with: [{ target: "UI-B" }] } }),
  el("UI-A", "component", "design"),
  el("UI-B", "component", "design"),
];
const PROFILE = { id: "PRF-1", process: "control", revision: "abcdef123456", created_at: "2026-01-01T10:00:00Z" };
const QUESTION = {
  id: "Q-1430",
  question: "Approve the change?",
  title: "Approve the change?",
  status: "open",
  audience: "team",
  agent: "analyst",
  options: ["accept", "retry"],
  timestamp: "2026-01-01T10:00:00.000Z",
};

/** Answers the listed tools; `fail` lists the tools that answer isError until cleared. */
async function stub(page: Page, answers: Record<string, unknown>, fail: Set<string>): Promise<Record<string, number>> {
  const calls: Record<string, number> = {};
  await page.route("**/mcp", async (route: Route) => {
    let body: { id?: number; method?: string; params?: { name?: string } } | undefined;
    try {
      body = route.request().postDataJSON();
    } catch {
      body = undefined;
    }
    const tool = body?.method === "tools/call" ? body.params?.name : undefined;
    if (!tool || !(tool in answers)) return route.continue();
    calls[tool] = (calls[tool] ?? 0) + 1;
    const result = fail.has(tool)
      ? { isError: true, content: [{ type: "text", text: `${tool} stub failure` }] }
      : { content: [{ type: "text", text: JSON.stringify(answers[tool]) }] };
    await route.fulfill({ contentType: "application/json", body: JSON.stringify({ jsonrpc: "2.0", id: body!.id, result }) });
  });
  return calls;
}

test("Profiler failure offers Retry, which reloads into «Pick a profile» @empty1430", async ({ page }, testInfo) => {
  const fail = new Set(["profile_list"]);
  const calls = await stub(page, { profile_list: [PROFILE] }, fail);
  await openElementViewByUrl(page, { time: "run", media: "dynamic", view: "run-profile" });
  const error = page.getByTestId("profiler-error");
  await expect(error).toBeVisible({ timeout: 15_000 });
  await expect(error).toContainText("Press Retry");
  const before = calls.profile_list ?? 0;
  fail.clear();
  await error.getByRole("button", { name: "Retry" }).click();
  await expect(page.getByTestId("profiler-pick-hint")).toBeVisible({ timeout: 15_000 });
  await expect(page.getByTestId("profiler-pick-hint")).toContainText("Pick a profile");
  await expect(error).toHaveCount(0);
  expect(calls.profile_list ?? 0).toBeGreaterThan(before);
  await testInfo.attach("profiler-after-retry", { body: await page.screenshot(), contentType: "image/png" });
});

test("Interaction failure offers Retry, which reloads into an empty-state hint @empty1430", async ({ page }, testInfo) => {
  const fail = new Set(["query_runtime"]);
  const calls = await stub(page, { list_all_elements: { elements: ELEMENTS }, query_runtime: { events: [], next_cursor: null } }, fail);
  await openElementViewByUrl(page, { elementId: "DSC-029", time: "run", media: "image", view: "run-interaction" });
  const banner = page.locator(".error-state", { hasText: "Interaction could not be shown" });
  await expect(banner).toBeVisible({ timeout: 15_000 });
  const before = calls.query_runtime ?? 0;
  fail.clear();
  await banner.getByRole("button", { name: "Retry" }).click();
  await expect(page.getByTestId("run-interaction-empty")).toBeVisible({ timeout: 15_000 });
  await expect(page.getByTestId("run-interaction-empty")).toBeVisible();
  await expect(banner).toHaveCount(0);
  expect(calls.query_runtime ?? 0).toBeGreaterThan(before);
  await testInfo.attach("run-interaction-after-retry", { body: await page.screenshot(), contentType: "image/png" });
});

test("Interaction without a drawable scenario says to pick one @empty1430", async ({ page }, testInfo) => {
  await stub(page, { list_all_elements: { elements: ELEMENTS.filter((e) => e.aspect === "design") } }, new Set());
  await openElementViewByUrl(page, { time: "design", media: "dynamic", view: "interaction" });
  await expect(page.getByTestId("interaction-empty-hint")).toBeVisible({ timeout: 15_000 });
  await expect(page.getByTestId("interaction-pick-scenario")).toContainText("Pick a scenario");
  await testInfo.attach("interaction-empty-hint", { body: await page.screenshot(), contentType: "image/png" });
});

test("Inbox detail pane sits beside the list @empty1430", async ({ page }, testInfo) => {
  await page.setViewportSize({ width: 1440, height: 800 });
  await stub(page, { inbox: { open_count: 1, open_count_owner: 0, open_count_team: 1, questions: [QUESTION] } }, new Set());
  const { baseUrl, mcpPort } = readPorts();
  await page.addInitScript(`window.__SPEC_EDITOR_MCP_PORT__=${mcpPort};`);
  await page.goto(`${baseUrl}?time=run&media=text&view=inbox`, { waitUntil: "load" });
  await expect(page.locator('[data-testid="view-inbox"]')).toBeVisible({ timeout: 15_000 });
  await page.locator('[data-testid="inbox-team-chip"] input').check();
  const row = page.locator(`.owner-inbox-screen-row[data-question-id="${QUESTION.id}"]`);
  await expect(row).toBeVisible();
  await row.locator(".owner-inbox-screen-row-main").click({ position: { x: 5, y: 5 } });
  const pane = page.locator(".inbox-details-panel-kind");
  await expect(pane).toBeVisible();
  const rowBox = (await row.boundingBox())!;
  const paneBox = (await pane.boundingBox())!;
  expect(paneBox.x, "detail pane starts right of the list").toBeGreaterThanOrEqual(rowBox.x + rowBox.width - 1);
  expect(paneBox.y, "detail pane is level with the list, not below it").toBeLessThan(rowBox.y + rowBox.height + 200);
  await testInfo.attach("inbox-detail-beside-list", { body: await page.screenshot(), contentType: "image/png" });
});
