import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl, step } from "./helpers.js";

/**
 * S57 — COM-510 selected element view: design × text card, run × text
 * events, run × image strip without the board, the Delivery tab in
 * design × dynamic and URL reproduction, each saved as a screenshot.
 *
 * @implements COM-510
 */
test("S57 design × text renders the element card @element-view-axes", async ({ page }) => {
  await openElementViewByUrl(page, { elementId: "MOD-1", time: "design", media: "text", viewTestId: "element-design-text" });
  for (const id of ["design-text", "design-attributes", "design-links", "design-acceptance"]) {
    await expect(page.locator(`[data-testid="${id}"]`).first()).toBeVisible();
  }
  await expect(page.locator(".mermaid, [data-testid*='mermaid']")).toHaveCount(0);
  await step(page, null, "s57-design-text", { description: "MOD-1, design × text" });
});

test("S57 run × text shows events, no card sections or board @element-view-axes", async ({ page }) => {
  await openElementViewByUrl(page, { elementId: "MOD-1", time: "run", media: "text", viewTestId: "element-runtime-text" });
  for (const id of ["design-plan", "design-acceptance", "design-deploy", "view-inbox", "delivery-board"]) {
    await expect(page.locator(`[data-testid="${id}"]`)).toHaveCount(0);
  }
  await step(page, null, "s57-run-text", { description: "MOD-1, run × text" });
});

test("S57 design × dynamic Delivery tab has the board and no stage strip @element-view-axes", async ({ page }) => {
  await openElementViewByUrl(page, { elementId: "MOD-1", time: "design", media: "dynamic" });
  await page.getByRole("tab", { name: "Delivery" }).or(page.getByRole("button", { name: "Delivery" })).first().click();
  const board = page.getByTestId("delivery-board");
  await expect(board).toBeVisible({ timeout: 15_000 });
  const strip = page.locator('[data-spec-id="WID-089"]');
  await expect(strip).toHaveCount(0);
  await step(page, null, "s57-delivery-tab", { description: "MOD-1, design × dynamic, Delivery" });
});

test("S57 the URL reproduces the view after reload @element-view-axes", async ({ page }) => {
  await openElementViewByUrl(page, { elementId: "MOD-1", time: "run", media: "text", window: "7d", viewTestId: "element-runtime-text" });
  await page.reload({ waitUntil: "load" });
  await expect(page.locator('[data-testid="element-runtime-text"]').first()).toBeVisible({ timeout: 15_000 });
  const params = new URL(page.url()).searchParams;
  expect([params.get("element"), params.get("time"), params.get("media"), params.get("window")]).toEqual(["MOD-1", "run", "text", "7d"]);
  await step(page, null, "s57-url", { description: "MOD-1, run × text reloaded from the URL" });
});

test("S57 design × dynamic right column is the lineage panel @element-view-axes", async ({ page }) => {
  await openElementViewByUrl(page, { elementId: "MOD-1", time: "design", media: "dynamic" });
  const panel = page.locator('[data-testid="lineage-panel"]');
  await expect(panel).toBeVisible({ timeout: 15_000 });
  await expect(page.locator('[data-testid="scenario-steps"]')).toHaveCount(0);
  await step(page, null, "s57-design-dynamic-lineage", { description: "MOD-1, design × dynamic, lineage" });
});

test("S57 run × dynamic right column is the lineage panel @element-view-axes", async ({ page }) => {
  await openElementViewByUrl(page, { elementId: "MOD-1", time: "run", media: "dynamic" });
  await expect(page.locator('[data-testid="lineage-panel"]')).toBeVisible({ timeout: 15_000 });
  await expect(page.locator('[data-testid="scenario-steps"]')).toHaveCount(0);
  await step(page, null, "s57-run-dynamic-lineage", { description: "MOD-1, run × dynamic, lineage" });
});

test("S57 a scenario's steps replace the lineage under media=dynamic @element-view-axes", async ({ page }) => {
  await openElementViewByUrl(page, { elementId: "DSC-029", time: "design", media: "dynamic" });
  const steps = page.locator('[data-testid="scenario-steps"]');
  await expect(steps).toBeVisible({ timeout: 15_000 });
  await expect(steps.locator('[data-testid="scenario-step"]').first()).toBeVisible();
  await expect(steps).toContainText("STP-4");
  await expect(page.locator('[data-testid="lineage-panel"]')).toHaveCount(0);
  await step(page, null, "s57-scenario-steps", { description: "DSC-029, design × dynamic, steps" });
});
