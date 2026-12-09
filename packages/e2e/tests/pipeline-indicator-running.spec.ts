import { expect, type Route } from "@playwright/test";
import { test } from "./console-guard.js";
import { openView } from "./helpers.js";

/**
 * Pipeline indicator (WID-091) with a running engine never reads «Pipeline
 * stopped» (SRC-BUG-310). pipeline_status answers late, as on the live stand;
 * it carries every fact the indicator needs.
 *
 * @implements WID-091
 */

const RUNNING = {
  engine_running: true,
  roles: { analyst: "working", coder: "working" },
  pool_parked: false,
  roles_without_account: [],
  stand_stale: false,
};

test("engine running never reads Pipeline stopped @pipeline-indicator-running", async ({ page }) => {
  await page.route("**/mcp", async (route: Route) => {
    let body: { id?: number; params?: { name?: string } } | undefined;
    try {
      body = route.request().postDataJSON();
    } catch {
      body = undefined;
    }
    if (body?.params?.name !== "pipeline_status") {
      await route.continue();
      return;
    }
    await new Promise((r) => setTimeout(r, 2000));
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        jsonrpc: "2.0",
        id: body.id,
        result: { content: [{ type: "text", text: JSON.stringify(RUNNING) }] },
      }),
    });
  });

  if (process.env.SPEC_EDITOR_LIVE_UI_URL) {
    await page.goto(process.env.SPEC_EDITOR_LIVE_UI_URL);
  } else {
    await openView(page, "board");
  }
  const indicator = page.locator('[data-spec-id="WID-091"]');
  await expect(indicator).toBeVisible();
  await expect(indicator).not.toHaveText(/Pipeline stopped/);
  await expect(indicator).toHaveAttribute("data-state", /^(normal|attention)$/);
  await expect(indicator).not.toHaveText(/Pipeline stopped/);
  await expect(page.locator("body")).not.toContainText("Pipeline stopped");
});
