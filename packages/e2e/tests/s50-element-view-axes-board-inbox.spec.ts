import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl, openView, readPorts, step } from "./helpers.js";

/**
 * S50 — WID-079 / COM-510: Board and Inbox open by page address as views of
 * the one element screen (screenshots saved as acceptance artifacts), and no
 * section pages exist: a section path or `?view=<section>` never renders a
 * separate page.
 *
 * @implements WID-079
 * @implements COM-510
 * @implements REQ-102
 */
test("S50 WID-079 Board opens by page address @element-view-axes", async ({ page }) => {
  await openView(page, "board");
  await expect(page.locator('[data-testid="delivery-board"]').first()).toBeVisible();
  await step(page, null, "element-view-axes-board", { description: "time=design, media=dynamic, tab Delivery: Board" });
  expect(page.url()).not.toMatch(/\/(board|inbox)(\/|$|\?)/);
});

test("S50 WID-079 Inbox opens by page address @element-view-axes", async ({ page }) => {
  await openView(page, "inbox");
  await expect(page.locator('[data-testid="view-inbox"]').first()).toBeVisible();
  await step(page, null, "element-view-axes-inbox", { description: "time=run, media=text: Inbox" });
  expect(page.url()).not.toMatch(/\/(board|inbox)(\/|$|\?)/);
});

for (const section of ["board", "inbox", "timeline", "agents", "ops", "runs", "incident"]) {
  test(`S50 WID-079 no section page: /${section} @element-view-axes`, async ({ page }) => {
    const ports = readPorts();
    await page.addInitScript(`window.__SPEC_EDITOR_MCP_PORT__=${ports.mcpPort};`);
    const response = await page.goto(`${ports.baseUrl}/${section}`, { waitUntil: "load", timeout: 90_000 });
    expect(response?.status()).toBe(404);
    await expect(page.locator('[data-testid="section-nav"]')).toHaveCount(0);
  });
}

test("S50 WID-079 design × text is the element card @element-view-axes", async ({ page }) => {
  await openElementViewByUrl(page, {
    elementId: "MOD-1",
    time: "design",
    media: "text",
    viewTestId: "element-design-text",
  });
  for (const id of ["design-text", "design-attributes", "design-links", "design-acceptance", "design-plan", "design-deploy"]) {
    await expect(page.locator(`[data-testid="${id}"]`).first()).toBeVisible();
  }
  // CON-131: one card per address.
  await expect(page.locator('[data-spec-id="WID-079"][data-testid="element-design-text"]')).toHaveCount(1);
  await expect(page.locator(".mermaid, [data-testid*='mermaid']")).toHaveCount(0);
  await step(page, null, "element-view-axes-card", { description: "MOD-1 element card, design × text" });
});

test("S50 WID-079 run × text is the subtree operation log @element-view-axes", async ({ page }) => {
  await openElementViewByUrl(page, {
    elementId: "MOD-1",
    time: "run",
    media: "text",
    viewTestId: "element-runtime-text",
  });
  // Follows WID-101: the event log is the RunTextLog widget, not a `runtime-last-events` list.
  await expect(page.locator('[data-testid="runtime-event-count"]').first()).toBeVisible();
  await expect(page.locator('[data-testid="run-text-log"]').first()).toBeVisible();
  for (const id of ["design-plan", "design-acceptance", "design-deploy", "view-inbox"]) {
    await expect(page.locator(`[data-testid="${id}"]`)).toHaveCount(0);
  }
  await step(page, null, "element-view-axes-run-text", { description: "MOD-1 run × text" });
});
