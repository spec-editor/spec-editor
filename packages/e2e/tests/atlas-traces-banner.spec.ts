import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl } from "./helpers.js";
import { atlasFixture } from "./atlas-fixture.js";

/**
 * Missing traces support shows one dismissible host-style banner in the header row.
 *
 * @implements REQ-183
 */
test("traces banner on an old bundle @atlas-traces-banner", async ({ page }) => {
  test.setTimeout(120_000);
  await page.setViewportSize({ width: 1440, height: 900 });
  await atlasFixture(page, { older: true });
  await openElementViewByUrl(page, { time: "design", media: "image", view: "atlas" });
  await expect(page.getByTestId("canvas")).toBeVisible({ timeout: 30_000 });
  const headerTop = (await page.locator("#atlas-toolbar-host").boundingBox())?.y;

  const tile = page.getByRole("tab", { name: /Traces/ }).first();
  await tile.hover();
  await tile.click();
  await expect(page.getByRole("tooltip")).toHaveCount(0);

  const banner = page.getByTestId("atlas-traces-notice");
  await expect(banner).toHaveCount(1);
  await expect(page.locator("#atlas-toolbar-host").getByTestId("atlas-traces-notice")).toBeVisible();
  await expect(page.getByRole("region", { name: "Knowledge canvas" }).getByText("Project overview").first()).toBeVisible();
  expect((await page.locator("#atlas-toolbar-host").boundingBox())?.y).toBe(headerTop);
  await page.screenshot({ path: test.info().outputPath("atlas-traces-banner.png") });
  await test.info().attach("atlas-traces-banner", { path: test.info().outputPath("atlas-traces-banner.png"), contentType: "image/png" });
  await page.getByTestId("atlas-traces-notice-dismiss").click();
  await expect(banner).toHaveCount(0);
});

test("traces tile on a new bundle shows no banner @atlas-traces-banner", async ({ page }) => {
  test.setTimeout(120_000);
  await page.setViewportSize({ width: 1440, height: 900 });
  await atlasFixture(page, { prepared: true });
  await page.addInitScript(() => localStorage.setItem("specEditor.treeFilter", "MOD")); // WID-126
  await openElementViewByUrl(page, { time: "design", media: "image", view: "atlas" });
  await expect(page.getByTestId("canvas")).toBeVisible({ timeout: 30_000 });
  await page.getByRole("tab", { name: /Traces/ }).first().click();
  await expect(page.getByTestId("view-trace")).toBeVisible();
  await expect(page.getByTestId("atlas-traces-notice")).toHaveCount(0);
  await expect.poll(() => page.evaluate(() => (window as any).__atlasEmbeddingTest.launches.some((l: any) => l?.representation === "traces"))).toBe(true);
});
