import { expect, type Page } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl } from "./helpers.js";

/**
 * S48 — an aspect click in the tree keeps the current time × media cell
 * (STE-018): time/media in the page address and the active media switcher
 * value never change; only Design × Text re-renders the diagram.
 *
 * @implements STE-018
 */
async function clickSources(page: Page): Promise<void> {
  await page.locator('[data-spec-id="WID-014"] [data-testid="tree-aspect-sources"]').click();
}

async function expectAxes(page: Page, time: string, media: string): Promise<void> {
  const params = new URL(page.url()).searchParams;
  expect(params.get("time")).toBe(time);
  expect(params.get("media")).toBe(media);
  await expect(page.locator(`[data-testid="axis-media-${media}"]`)).toHaveClass(/active/);
}

for (const [time, media] of [["design", "image"], ["run", "text"]] as const) {
  test(`S48 aspect click keeps ${time} x ${media} @aspect-keeps-axes`, async ({ page }) => {
    await openElementViewByUrl(page, { elementId: "MOD-1", time, media });
    await clickSources(page);
    await expectAxes(page, time, media);
  });
}
