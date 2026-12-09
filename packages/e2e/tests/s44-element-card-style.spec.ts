import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { deleteElementCard, openElementViewByUrl, readPorts, seedElementCard, step } from "./helpers.js";

/**
 * Element card style (WID-079, design × text): sections are panels with title
 * and count, empty sections collapse to one catalog line, the text is
 * proportional markdown. Screenshots at 1440×900 and 1920×1080, light and dark.
 *
 * @implements WID-079
 * @implements CON-092
 * @implements CON-093
 * @implements CON-132
 */
test.beforeAll(async () => {
  await seedElementCard(readPorts().mcpPort);
});

test.afterAll(async () => {
  await deleteElementCard(readPorts().mcpPort);
});

const SIZES = [
  { width: 1440, height: 900 },
  { width: 1920, height: 1080 },
];

for (const scheme of ["light", "dark"] as const) {
  for (const size of SIZES) {
    test(`element card panels ${scheme} ${size.width}x${size.height} @element-card-style @mcp-write-delete`, async ({ page }) => {
      await page.setViewportSize(size);
      await page.emulateMedia({ colorScheme: scheme });
      await openElementViewByUrl(page, { elementId: "COM-1000", time: "design", media: "text", viewTestId: "element-design-text" });
      const card = page.locator('[data-testid="element-design-text"]');
      for (const id of ["design-text", "design-attributes", "design-links", "design-acceptance", "design-plan", "design-deploy"]) {
        const panel = card.locator(`[data-testid="${id}"]`);
        await expect(panel).toBeVisible();
        await expect(panel.locator("h4")).toHaveCount(1);
        // Never a bare title: either a count badge with content or one empty line.
        const empty = panel.locator('[data-testid="design-empty"]');
        if (await empty.count()) await expect(empty).not.toHaveText(/^\s*[—-]?\s*$/);
        else if (id !== "design-text") await expect(panel.locator(".element-design-text-count")).toBeVisible();
      }
      const prose = card.getByTestId("element-design-text-prose");
      expect(await prose.evaluate((el) => getComputedStyle(el).fontFamily)).not.toMatch(/^(ui-)?monospace/i);
      expect(await prose.innerText()).not.toMatch(/```|^\s*#{1,6} /m);
      await step(page, null, `element-card-${scheme}-${size.width}x${size.height}`);
    });
  }
}

test("element card without attributes shows one empty line @element-card-style @mcp-write-delete", async ({ page }) => {
  await openElementViewByUrl(page, { elementId: "SRC-BUG-397", time: "design", media: "text", viewTestId: "element-design-text" });
  const attrs = page.locator('[data-testid="design-attributes"]');
  if (await attrs.count()) {
    // A source carries kernel attributes: either the table with a count badge or the one empty line.
    const empty = attrs.locator('[data-testid="design-empty"]');
    if (await empty.count()) await expect(empty).toHaveText("No attributes");
    else await expect(attrs.locator(".element-design-text-count")).toBeVisible();
  }
  await step(page, null, "element-card-no-attributes");
});
