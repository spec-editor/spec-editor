import { expect, type Page } from "@playwright/test";
import { test } from "./console-guard.js";
import { openView, readPorts, step, type ViewMode } from "./helpers.js";

/**
 * Removed views (SCR-014, COM-669): `?view=<removed id>` opens the default
 * view with no toast and no console error, and the registry holds none of
 * the six removed ids.
 *
 * Next.js always renders an empty, visually hidden route announcer
 * (`#__next-route-announcer__`, `role="alert"`); it is not an error toast,
 * so it is excluded.
 */

const REMOVED_IDS = ["agents", "runs", "prompts", "pipeline", "incident", "beforeafter"];
const ERROR_TOAST = '[role="alert"]:not(#__next-route-announcer__), .toast-error, [data-testid="error-toast"]';

async function openRemovedView(page: Page, id: string): Promise<string[]> {
  const errors: string[] = [];
  page.on("console", (m) => m.type() === "error" && errors.push(m.text()));
  const ports = readPorts();
  await page.addInitScript(`window.__SPEC_EDITOR_MCP_PORT__=${ports.mcpPort};`);
  await page.goto(`${ports.baseUrl}?view=${id}`, { waitUntil: "load", timeout: 90_000 });
  await page.waitForFunction(
    () => (window as unknown as { __specEditor?: { plugins?: { status?: string } } }).__specEditor?.plugins?.status === "ready",
  );
  // Loading has finished: the removed id falls back to the default view and
  // the address no longer names it.
  await expect.poll(() => new URL(page.url()).searchParams.get("view")).not.toBe(id);
  return errors;
}

function registeredViewIds(page: Page): Promise<string[]> {
  return page.evaluate(() =>
    [...(window as unknown as { __specEditor: { api: { getRegisteredViewIds(): string[] } } }).__specEditor.api.getRegisteredViewIds()],
  );
}

/**
 * @implements COM-669
 * @implements SCR-014
 */
test("?view=runs opens the default view with no console error @removed-views @view-registry", async ({ page }) => {
  const errors = await openRemovedView(page, "runs");
  await expect(page.locator(ERROR_TOAST)).toHaveCount(0);
  await expect(page.locator('[data-testid="view-runs"]')).toHaveCount(0);
  expect(errors).toEqual([]);
  const ids = await registeredViewIds(page);
  for (const removed of REMOVED_IDS) expect(ids).not.toContain(removed);
});

/**
 * @implements SCR-014
 * @implements COM-669
 */
test("?view=agents opens the default view @removed-views", async ({ page }) => {
  const errors = await openRemovedView(page, "agents");
  await expect(page.locator(ERROR_TOAST)).toHaveCount(0);
  // No Agents view: no org graph, agent inspector, run-task form or worker control.
  await expect(page.locator('[data-testid="view-agents"]')).toHaveCount(0);
  await expect(page.locator('[data-testid="run-agent-form"]')).toHaveCount(0);
  await expect(page.locator('[data-testid^="worker-toggle-"], [data-testid^="ops-worker-toggle-"]')).toHaveCount(0);
  expect(errors).toEqual([]);
  await step(page, null, "view-agents-default-view");
});

/**
 * Smoke test (COM-1491, operation smoke_open_registered_views): opens, by
 * address, Design and Run × Text, Graph (media=image) and Dynamic at
 * 1440×900 on the fixture stand. Each address must mount a view root marker
 * and log no console error; the failure names every address whose marker
 * did not mount.
 *
 * @implements COM-1491
 * @implements SCR-014
 */
test("every registered Design/Run × Text/Graph/Dynamic view mounts its root marker @removed-views", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  const errors: string[] = [];
  page.on("console", (m) => m.type() === "error" && errors.push(m.text()));
  const notMounted: string[] = [];
  // "editor" is no longer registered: the Design × Graph cell shows atlas, trace and overview.
  const views: ViewMode[] = ["diagram", "trace", "overview", "board", "inbox", "lifecycle"];
  for (const view of views) {
    try {
      await openView(page, view);
    } catch (e) {
      notMounted.push(`${view}: ${(e as Error).message}`);
    }
  }
  // Run × Dynamic has no named root in the shared view table: any view root must mount.
  const ports = readPorts();
  await page.goto(`${ports.baseUrl}?time=run&media=dynamic`, { waitUntil: "load", timeout: 90_000 });
  const dynamic = await page
    .locator('[data-testid^="view-"], [data-testid="delivery-board"]')
    .first()
    .waitFor({ state: "visible", timeout: 15_000 })
    .then(() => true, () => false);
  if (!dynamic) notMounted.push("run×dynamic");
  expect(notMounted, `views whose root marker did not mount: ${notMounted.join(", ")}`).toEqual([]);
  expect(errors).toEqual([]);
});
