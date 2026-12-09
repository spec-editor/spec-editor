import { expect, type Page } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl } from "./helpers.js";

/**
 * S56 — run × image, tab «Interaction»: the run selector preselects the newest
 * run of the scenario in the address. The model and the operation events are
 * stubbed at `list_all_elements` / `query_runtime` so the runs are deterministic.
 *
 * @implements CON-042
 */
const el = (id: string, element_type: string, aspect: string, extra: Record<string, unknown> = {}) => ({
  id,
  title: id,
  aspect,
  element_type,
  children: [],
  ...extra,
});
const link = (...targets: string[]) => ({ interacts_with: targets.map((target) => ({ target })) });

const ELEMENTS = [
  el("DSC-029", "scenario", "user_scenarios", { children: ["STP-A", "STP-B"] }),
  el("STP-A", "step", "user_scenarios", { relationships: { ...link("UI-A", "UI-B"), next_step: [{ target: "STP-B" }] } }),
  el("STP-B", "step", "user_scenarios", { relationships: link("UI-A", "UI-B") }),
  el("UI-A", "component", "design"),
  el("UI-B", "component", "design"),
];

async function stubModel(page: Page, elements: unknown[] = ELEMENTS, empty = false): Promise<void> {
  const now = Date.now();
  const events = empty ? [] : [
    { element_id: "UI-A", ts: new Date(now - 5 * 3600e3).toISOString(), run_id: "RUN-old" },
    { element_id: "UI-B", ts: new Date(now - 1 * 3600e3).toISOString(), run_id: "RUN-new" },
  ];
  await page.route("**/mcp", async (route) => {
    const body = route.request().postDataJSON() as { id?: number; method?: string; params?: { name?: string } };
    const tool = body?.method === "tools/call" ? body.params?.name : undefined;
    let payload: unknown;
    if (tool === "list_all_elements") payload = { elements };
    else if (tool === "query_runtime") payload = { events, next_cursor: null };
    else return route.continue();
    await route.fulfill({
      contentType: "application/json",
      body: JSON.stringify({ jsonrpc: "2.0", id: body.id, result: { content: [{ type: "text", text: JSON.stringify(payload) }] } }),
    });
  });
}

test("s56-run-interaction preselects the newest run of the scenario @s56-run-interaction", async ({ page }) => {
  await stubModel(page);
  await openElementViewByUrl(page, { elementId: "DSC-029", time: "run", media: "image", view: "run-interaction", window: "24h" });
  const select = page.locator('[data-testid="run-interaction-run"]');
  await expect(select).toBeVisible({ timeout: 15_000 });
  await expect(select).toHaveValue("RUN-new");
  await expect(select).not.toHaveValue("__all");
  const lanes = page.locator('[data-testid="interaction-diagram"] svg .actor-top');
  await expect(lanes.first()).toBeVisible({ timeout: 15_000 });
  expect(await lanes.count()).toBeGreaterThanOrEqual(2);
});

const SPLIT = [
  el("DSC-029", "scenario", "user_scenarios", { children: ["STP-A", "STP-B"] }),
  el("STP-A", "step", "user_scenarios", { relationships: { ...link("UI-A"), next_step: [{ target: "STP-B" }] } }),
  el("STP-B", "step", "user_scenarios", { relationships: link("UI-B") }),
  el("UI-A", "component", "design"),
  el("UI-B", "component", "design"),
];

test("run interaction narrowed to one run shows only its steps @run-interaction-run", async ({ page }) => {
  await stubModel(page, SPLIT);
  await openElementViewByUrl(page, { elementId: "DSC-029", time: "run", media: "image", view: "run-interaction", window: "24h" });
  const select = page.locator('[data-testid="run-interaction-run"]');
  await expect(select).toBeVisible({ timeout: 15_000 });
  const diagram = page.locator('[data-testid="interaction-diagram"] svg');

  await select.selectOption("__all");
  await expect(diagram).toContainText("STP-A", { timeout: 15_000 });
  await expect(diagram).toContainText("STP-B");
  await expect(diagram).toContainText(/STP-A[^]*x1/);
  await expect(diagram).toContainText(/STP-B[^]*x1/);

  await select.selectOption("RUN-old");
  await expect(diagram).toContainText("STP-A", { timeout: 15_000 });
  await expect(diagram).not.toContainText("STP-B");
});

test("run interaction uses the shared viewer toolbar and viewport @run-interaction-viewer", async ({ page }) => {
  await stubModel(page);
  await openElementViewByUrl(page, { elementId: "DSC-029", time: "run", media: "image", view: "run-interaction", window: "24h" });
  for (const id of ["interaction-fit", "interaction-zoom-out", "interaction-zoom-in"]) {
    await expect(page.locator(`[data-testid="${id}"]`)).toBeVisible({ timeout: 15_000 });
  }
  const host = page.locator('[data-testid="interaction-diagram"]');
  await expect(host.locator("svg")).toBeVisible({ timeout: 15_000 });
  const before = await host.evaluate((n) => (n as HTMLElement).style.transform);
  const box = (await page.locator('[data-testid="interaction-viewport"]').boundingBox())!;
  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
  await page.keyboard.down("Meta");
  await page.mouse.wheel(0, -300);
  await page.keyboard.up("Meta");
  await expect.poll(() => host.evaluate((n) => (n as HTMLElement).style.transform)).not.toBe(before);
});

const THREE = [
  el("DSC-029", "scenario", "user_scenarios", { children: ["STP-A", "STP-B", "STP-C"] }),
  el("STP-A", "step", "user_scenarios", { relationships: { ...link("UI-A"), next_step: [{ target: "STP-B" }] } }),
  el("STP-B", "step", "user_scenarios", { relationships: { ...link("UI-B"), next_step: [{ target: "STP-C" }] } }),
  el("STP-C", "step", "user_scenarios", { relationships: link("UI-C") }),
  el("UI-A", "component", "design"),
  el("UI-B", "component", "design"),
  el("UI-C", "component", "design"),
];

test("run interaction shows steps that happened @run-interaction", async ({ page }) => {
  await stubModel(page, THREE);
  await openElementViewByUrl(page, { elementId: "DSC-029", time: "run", media: "image", view: "run-interaction", window: "24h" });
  const select = page.locator('[data-testid="run-interaction-run"]');
  await expect(select).toBeVisible({ timeout: 15_000 });
  await select.selectOption("__all");
  const diagram = page.locator('[data-testid="interaction-diagram"] svg');
  await expect(diagram).toContainText("STP-A", { timeout: 15_000 });
  await expect(diagram).toContainText("STP-B");
  await expect(diagram).not.toContainText("STP-C");
  await expect(diagram).toContainText(/STP-A[^]*x1/);
  await expect(diagram).toContainText(/STP-B[^]*x1/);
});

test("run interaction toolbar Fit/−/+ change the diagram transform @run-interaction", async ({ page }) => {
  await stubModel(page);
  await openElementViewByUrl(page, { elementId: "DSC-029", time: "run", media: "image", view: "run-interaction", window: "24h" });
  const host = page.locator('[data-testid="interaction-diagram"]');
  await expect(host.locator("svg")).toBeVisible({ timeout: 15_000 });
  const transform = () => host.evaluate((n) => (n as HTMLElement).style.transform);
  const fitted = await transform();
  await page.locator('[data-testid="interaction-zoom-in"]').click();
  await expect.poll(transform).not.toBe(fitted);
  const zoomedIn = await transform();
  await page.locator('[data-testid="interaction-zoom-out"]').click();
  await expect.poll(transform).not.toBe(zoomedIn);
  await page.locator('[data-testid="interaction-zoom-in"]').click();
  await expect.poll(transform).not.toBe(fitted);
  await page.locator('[data-testid="interaction-fit"]').click();
  await expect.poll(transform).toBe(fitted);
});

/**
 * @implements COM-1492 — no run-time data in the window: the run selector stays
 * mounted and the view shows «no events in this window».
 */
test.describe("run interaction empty window @run-interaction", () => {
  test.use({ viewport: { width: 1440, height: 900 } });
  test("run interaction keeps its marker with an empty-state text when the window holds no events @run-interaction", async ({ page }) => {
    await stubModel(page, ELEMENTS, true);
    await openElementViewByUrl(page, { elementId: "DSC-029", time: "run", media: "image", view: "run-interaction", window: "24h" });
    await expect(page.locator('[data-testid="run-interaction-run"]')).toBeVisible({ timeout: 15_000 });
    await expect(page.locator('[data-testid="run-interaction-empty"]')).toHaveText("no events in this window");
  });
});

test.describe("run-image single tablist @run-interaction", () => {
  test.use({ viewport: { width: 1440, height: 900 } });
  for (const view of ["lifecycle", "run-interaction"]) {
    test(`run-image single tablist on view=${view} @run-interaction`, async ({ page }) => {
      await stubModel(page);
      await openElementViewByUrl(page, { time: "run", media: "image", view });
      // The axis matrix (WID-012) owns every tablist; the view adds no inner one.
      await expect(page.locator('[data-spec-id="WID-012"] [role="tablist"]').first()).toBeVisible();
      await expect(page.getByTestId("view-run-image").locator('[role="tablist"]:not([data-spec-id="WID-012"] *)')).toHaveCount(0);
      await expect(page.locator('[data-testid="run-image-tab-trace"]')).toHaveCount(0);
      await expect(page.locator('[data-testid="run-image-tab-interaction"]')).toHaveCount(0);
    });
  }
});
