import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl, readPorts, step } from "./helpers.js";

/**
 * S40 — WID-079 / COM-510.render_view for a selected element:
 * - design × text, with or without `time`/`media` in the address, is the
 *   element card in the centre (text, attributes, links, acceptance with its
 *   last verify result, plan and tasks, the awaited deploy); no open
 *   questions and no Mermaid diagram;
 * - run × text is only the element's run-time events summary: no plan and
 *   tasks, verify results, open questions or awaited deploy, and never the
 *   global Inbox.
 * Screenshots saved as acceptance artifacts.
 *
 * @implements COM-510
 * @implements WID-079
 */
const CARD_SECTIONS = ["design-text", "design-attributes", "design-links", "design-acceptance", "design-plan", "design-deploy"];

test("S40 WID-079 design text is the element card, with or without axes in the address @element-view-axes", async ({ page }) => {
  await openElementViewByUrl(page, { elementId: "MOD-1", time: "design", media: "text", viewTestId: "element-design-text" });
  const card = page.locator('[data-spec-id="WID-079"][data-testid="element-design-text"]');
  await expect(card).toHaveCount(1); // CON-131: one card per address
  for (const section of CARD_SECTIONS) {
    await expect(card.locator(`[data-testid="${section}"]`)).toBeVisible();
  }
  await expect(page.locator('[data-spec-id="WID-010"]')).toHaveCount(0);
  await expect(page.locator('[data-testid="runtime-questions"]')).toHaveCount(0);
  await step(page, null, "wid-079-design-text-card", { description: "MOD-1, time=design, media=text" });

  const ports = readPorts();
  await page.goto(`${ports.baseUrl}?element=MOD-1`, { waitUntil: "load", timeout: 90_000 });
  await expect(card).toBeVisible({ timeout: 15_000 });
  for (const section of CARD_SECTIONS) {
    await expect(card.locator(`[data-testid="${section}"]`)).toBeVisible();
  }
  await expect(page.locator('[data-spec-id="WID-010"]')).toHaveCount(0);
  await step(page, null, "wid-079-design-text-card-no-axes", { description: "MOD-1, no time/media in the address" });
});

test("S40 WID-079 run text of a selected element is its events summary @element-runtime-text @element-view-axes", async ({ page }) => {
  await openElementViewByUrl(page, {
    elementId: "MOD-1",
    time: "run",
    media: "text",
    window: "4w",
    viewTestId: "element-runtime-text",
  });
  const view = page.locator('[data-spec-id="WID-079"][data-testid="element-runtime-text"]');
  await expect(view.locator('[data-testid="runtime-event-count"], [data-testid="view-card-unavailable"]').first()).toBeVisible();
  for (const absent of ["design-plan", "design-task", "design-acceptance", "design-deploy", "runtime-questions", "view-inbox"]) {
    await expect(page.locator(`[data-testid="${absent}"]`)).toHaveCount(0);
  }
  await step(page, null, "element-runtime-text", { description: "MOD-1, time=run, media=text, window=4w" });
});
