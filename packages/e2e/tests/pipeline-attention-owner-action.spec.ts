import fs from "node:fs";
import path from "node:path";
import { expect, type Page, type Route } from "@playwright/test";
import { test } from "./console-guard.js";
import { openView } from "./helpers.js";

/**
 * CON-151 — the header pipeline indicator shows attention only when the owner has an action,
 * and its text names it. pipeline_status is mocked twice: role configuration gaps only, then a parked pool.
 *
 * @implements CON-151
 */

type Json = Record<string, unknown>;

const BASE: Json = {
  engine_running: true,
  roles: { coder: "working", tester: "working" },
  pool_parked: false,
  stand_stale: false,
};

async function mockStatus(page: Page, extra: Json): Promise<void> {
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
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        jsonrpc: "2.0",
        id: body.id,
        result: { content: [{ type: "text", text: JSON.stringify({ ...BASE, ...extra }) }] },
      }),
    });
  });
}

async function shot(page: Page, name: string): Promise<void> {
  const info = test.info();
  const file = path.join(info.outputDir, `${name}.png`);
  await fs.promises.mkdir(info.outputDir, { recursive: true });
  await page.locator('[data-spec-id="WID-091"]').screenshot({ path: file });
  await info.attach(name, { path: file, contentType: "image/png" });
}

const errorUi = (page: Page) => page.locator('.error-state, [role="alert"]:not(#__next-route-announcer__), .toast-error');

test("CON-151 indicator is not attention for config-only gaps @pipeline-attention-owner-action", async ({ page }) => {
  await mockStatus(page, { roles_without_account: ["coder"], roles_without_model: ["tester"] });
  await openView(page, "board");
  const indicator = page.locator('[data-spec-id="WID-091"]');
  await expect(indicator).toHaveAttribute("data-state", "normal");
  await expect(indicator).not.toHaveAttribute("data-state", "attention");
  await expect(errorUi(page)).toHaveCount(0);
  await shot(page, "header-indicator-config-gap-normal");
});

test("CON-151 indicator is attention naming the owner action @pipeline-attention-owner-action", async ({ page }) => {
  await mockStatus(page, { pool_parked: true, roles_without_account: ["coder"] });
  await openView(page, "board");
  const indicator = page.locator('[data-spec-id="WID-091"]');
  await expect(indicator).toHaveAttribute("data-state", "attention");
  await expect(indicator).toHaveAttribute("title", /Free or add an account/);
  await expect(errorUi(page)).toHaveCount(0);
  await shot(page, "header-indicator-owner-action-attention");
});
