import { expect, type Page } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl } from "./helpers.js";

/**
 * Design × Text has one column-3 tile for the element card, labelled Spec,
 * and no Diagram tile, Mermaid diagram or diagram type chips (a Design × Graph
 * view, WID-094).
 *
 * @implements CON-099
 */
async function expectNoDiagram(page: Page): Promise<void> {
  const tiles = page.locator('[data-testid="axis-switcher-view"] [data-axis-column="3"]');
  const labels = (await tiles.allTextContents()).map((t) => t.trim());
  expect(labels.filter((l) => l === "Spec")).toHaveLength(1);
  expect(labels.filter((l) => /diagram/i.test(l))).toHaveLength(0);
  await expect(page.locator('[data-spec-id="WID-010"]')).toHaveCount(0);
  await expect(page.locator(".diagram-types")).toHaveCount(0);
  await expect(page.locator(".diagram-types button")).toHaveCount(0);
}

test("@design-text-no-diagram Design × Text shows Spec tile and no diagram", async ({ page }) => {
  await openElementViewByUrl(page, { time: "design", media: "text" });
  await expectNoDiagram(page);

  const header = page.locator(".aspect-header").first();
  await header.waitFor({ state: "visible", timeout: 15_000 });
  await header.click();
  await expectNoDiagram(page);
});
