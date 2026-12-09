import { expect, type Page } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl } from "./helpers.js";

/**
 * S53 — an aspect click in the tree (STE-018) shows no diagram in
 * Design × Text, keeps media=image in Design × Image, and the Design × Image
 * aspect overview (WID-081) follows the tree selection.
 *
 * @implements STE-018
 * @implements WID-081
 */
async function clickSources(page: Page): Promise<void> {
  await page.locator('[data-spec-id="WID-014"] [data-testid="tree-aspect-sources"]').click();
}

test("S53 Design x Text aspect click shows no diagram and no type chips @design-text-no-diagram", async ({ page }) => {
  await openElementViewByUrl(page, { elementId: "MOD-1", time: "design", media: "text", viewTestId: "element-design-text" });
  await clickSources(page);
  const params = new URL(page.url()).searchParams;
  expect(params.get("time")).toBe("design");
  expect(params.get("media")).toBe("text");
  await expect(page.locator('[data-spec-id="WID-010"] svg')).toHaveCount(0);
  await expect(page.locator(".diagram-types")).toHaveCount(0);
});

test("S53 Design x Image aspect click keeps media=image and the overview @design-image-diagram", async ({ page }) => {
  await openElementViewByUrl(page, { elementId: "MOD-1", time: "design", media: "image", view: "atlas", viewTestId: "view-atlas" });
  await clickSources(page);
  const params = new URL(page.url()).searchParams;
  expect(params.get("time")).toBe("design");
  expect(params.get("media")).toBe("image");
  await expect(page.locator('[data-testid="axis-media-image"]')).toHaveClass(/active/);
  await expect(page.getByTestId("canvas")).toBeVisible();
});

test("S53 aspect overview follows the tree selection @aspect-overview", async ({ page }) => {
  // REQ-206: WID-081 has its own Overview tab; Atlas owns Model and Traces.
  await openElementViewByUrl(page, { elementId: "MOD-1", time: "design", media: "image", view: "overview", viewTestId: "view-overview" });
  const nodes = page.locator('[data-spec-id="WID-081"] [data-testid="aspect-overview-node"]');
  await clickSources(page);
  await expect(page.locator('[data-spec-id="WID-081"]')).toBeVisible();
  await expect(nodes.first()).toBeVisible();
  expect(await nodes.count()).toBeGreaterThan(0);
  const params = new URL(page.url()).searchParams;
  expect(params.get("time")).toBe("design");
  expect(params.get("media")).toBe("image");
});
