import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { deleteElementCard, openElementViewByUrl, readPorts, seedElementCard } from "./helpers.js";

/**
 * S85 — Design × Text mounts the element card exactly once per address
 * (CON-131) and its prose block is found by a stable test id, in both
 * themes at 1440×900 (CON-132).
 *
 * @implements CON-131
 * @implements CON-132
 * @implements WID-079
 */
test.beforeAll(async () => {
  await seedElementCard(readPorts().mcpPort);
});

test.afterAll(async () => {
  await deleteElementCard(readPorts().mcpPort);
});

const CARD = '[data-spec-id="WID-079"][data-testid="element-design-text"]';

test("S85 CON-131 element card is mounted once on design x text @element-card-once @mcp-write-delete", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await openElementViewByUrl(page, { elementId: "COM-1000", time: "design", media: "text", viewTestId: "element-design-text" });
  await expect(page.locator(CARD)).toHaveCount(1);
});

for (const theme of ["light", "dark"] as const) {
  test(`S85 CON-132 prose block has a stable test id, ${theme} @element-card-style @mcp-write-delete`, async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.addInitScript((t) => localStorage.setItem("theme", t), theme);
    await openElementViewByUrl(page, { elementId: "COM-1000", time: "design", media: "text", viewTestId: "element-design-text" });
    await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
    await expect(page.locator(CARD).locator('[data-testid="element-design-text-prose"]')).toHaveCount(1);
    await expect(page.locator('[data-testid="element-design-text-prose"]')).toBeVisible();
  });
}
