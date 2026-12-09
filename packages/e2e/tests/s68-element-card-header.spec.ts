import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { deleteElementCard, openElementViewByUrl, readPorts, seedElementCard, step } from "./helpers.js";

/**
 * Element card header (CON-094, design × text): breadcrumb with the aspect and
 * the parent, title, id badge, status, type and delivery chips, source chip,
 * last change and the card's actions.
 * Screenshots at 1440×900 and 1920×1080, light and dark.
 *
 * @implements CON-094
 */
const SIZES = [
  { width: 1440, height: 900 },
  { width: 1920, height: 1080 },
];

test.beforeAll(async () => {
  await seedElementCard(readPorts().mcpPort);
});

test.afterAll(async () => {
  await deleteElementCard(readPorts().mcpPort);
});

for (const scheme of ["light", "dark"] as const) {
  for (const size of SIZES) {
    test(`element card header ${scheme} ${size.width}x${size.height} @element-card-header @mcp-write-delete`, async ({ page }) => {
      await page.setViewportSize(size);
      await page.emulateMedia({ colorScheme: scheme });
      await openElementViewByUrl(page, { elementId: "COM-1000", time: "design", media: "text", viewTestId: "element-design-text" });
      const header = page.locator('[data-testid="design-header"]');
      await expect(header.locator('[data-testid="design-header-id"]')).toHaveText("COM-1000");
      await expect(header.locator('[data-testid="design-header-title"]')).toHaveText("Ensure .mcp.json defines specEditor");
      await expect(header.locator('[data-testid="design-header-status"]')).toHaveText("reviewed");
      await expect(header.locator('[data-testid="design-header-status"] svg')).toHaveCount(1);
      await expect(header.locator('[data-testid="design-header-aspect"]')).toHaveText("modules");
      await expect(header.locator('[data-testid="design-header-type"]')).toHaveText("component");
      await expect(header.locator('[data-testid="design-header-parent"]')).toHaveText("VS Code extension");
      await expect(header.locator('[data-testid="design-header-parent"]')).toHaveAttribute("data-element-id", "MOD-003");
      await expect(header.locator('[data-testid="design-header-source"]')).toHaveText("SRC-BUG-397");
      await expect(header.locator('[data-testid="design-header-last-change"]')).toHaveText(/^Updated .+/);
      await expect(header.locator('[data-testid="design-header-last-change"] time')).toHaveAttribute("datetime", /\d{4}-\d{2}-\d{2}/);
      // The header keeps its order: breadcrumb, title and id, chip row, last change.
      const order = await header.locator('[data-testid^="design-header-"]').evaluateAll((els) => els.map((e) => e.getAttribute("data-testid")));
      expect(order).toEqual(
        ["breadcrumb", "aspect", "parent", "title", "id", "chips", "status", "type", "delivery", "source", "last-change"].map((k) => `design-header-${k}`),
      );
      await expect(header.locator('[data-testid="element-discuss-button"]')).toHaveText("Discuss");
      await expect(header.locator('[data-testid="design-reanalyze-button"]')).toHaveText("Re-analyze");
      await expect(header.locator('[data-testid="design-open-vscode"]')).toHaveText("Open in VS Code");
      await expect(header.locator('[data-testid="design-open-vscode"]')).toHaveAttribute("href", /^vscode:\/\/file\/.*COM-1000/);
      await step(page, null, `element-card-header-${scheme}-${size.width}x${size.height}`);
    });
  }
}
