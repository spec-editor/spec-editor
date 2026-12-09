import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { deleteElementCard, openElementViewByUrl, readPorts, seedElementCard, step } from "./helpers.js";

/**
 * Element card Attributes and Links (CON-095, design × text): Attributes is
 * a key/value table with kernel keys first; Links are grouped by relationship
 * type with element chips. Screenshots at 1440×900 and 1920×1080, light and dark.
 *
 * @implements CON-095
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
    test(`element card attributes and links ${scheme} ${size.width}x${size.height} @element-card-attributes-links @mcp-write-delete`, async ({ page }) => {
      await page.setViewportSize(size);
      await page.emulateMedia({ colorScheme: scheme });
      await openElementViewByUrl(page, { elementId: "COM-1000", time: "design", media: "text", viewTestId: "element-design-text" });
      const table = page.locator('[data-testid="design-attributes"] table[data-testid="design-attributes-table"]');
      await expect(table).toBeVisible();
      // One row per own attribute: key in the header cell, value beside it; no key: JSON lines.
      // The table also lists the attributes the type declares; this row is the element's own.
      await expect(table.locator('tr[data-attr="interface"] th')).not.toBeEmpty();
      await expect(table.locator('tr[data-attr="interface"] td')).toHaveText("ensure_mcp_json()");
      await expect(page.locator('[data-testid="design-attributes"]')).not.toContainText(/[{}]|interface:/);
      const links = page.locator('[data-testid="design-links"]');
      const source = links.locator('[data-testid="design-link-group"][data-role="derived_from"] [data-element-id="SRC-BUG-397"]');
      await expect(source).toContainText("SRC-BUG-397");
      await expect(source).toContainText("VS Code migrates the MCP definition");
      const parent = links.locator('[data-testid="design-link-group"][data-role="parent"] [data-element-id="MOD-003"]');
      await expect(parent).toContainText("MOD-003");
      await expect(parent).toContainText("VS Code extension");
      await step(page, null, `element-card-attributes-links-${scheme}-${size.width}x${size.height}`);
    });
  }
}
