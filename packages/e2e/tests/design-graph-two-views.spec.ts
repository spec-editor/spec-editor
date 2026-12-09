import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { atlasFixture } from "./atlas-fixture.js";
import { openElementViewByUrl } from "./helpers.js";

/** @implements REQ-178 — matrix entry, both embedded tiles and Back to the previous section. The WID-081 Overview is a third, non-embedded tile. */
test("Design × Graph offers Traces and Model; Back restores each tile and the previous section @design-graph-two-views", async ({ page }) => {
  test.setTimeout(120_000);
  await atlasFixture(page, { prepared: true });
  // WID-126: Traces without an element or tree filter shows only a prompt, so scope the section to MOD-1.
  await openElementViewByUrl(page, { elementId: "MOD-1", time: "run", media: "image", view: "lifecycle" });
  await expect(page.getByTestId("view-run-image")).toBeVisible();
  const previousSection = page.url();

  // Enter through the matrix, so history includes the section we came from.
  await page.getByTestId("axis-time-design").click();
  const tiles = page.getByTestId("axis-switcher-view").locator('[role="tab"]:enabled');
  await expect(tiles).toHaveCount(3);
  expect((await tiles.allTextContents()).sort()).toEqual(["Model", "Overview", "Traces"]);
  const tracing = page.getByTestId("axis-view-trace");
  const atlas = page.getByTestId("axis-view-atlas");
  await expect(tracing).toBeVisible();
  await expect(atlas).toBeVisible();
  await expect(page.getByTestId("canvas")).toBeVisible({ timeout: 30_000 });

  const expectTile = async (view: "trace" | "atlas") => {
    await expect(page.getByTestId(`view-${view}`)).toBeVisible();
    await expect(page.getByTestId(`view-${view}`).locator(".se-atlas")).toHaveAttribute("data-chrome", "host");
    await expect(page.getByTestId(`axis-view-${view}`)).toHaveAttribute("aria-selected", "true");
    await expect.poll(() => {
      const query = new URL(page.url()).searchParams;
      return [query.get("time"), query.get("media"), query.get("view")];
    }).toEqual(["design", "image", view]);
    await expect(page.locator("#atlas-toolbar-host").getByRole("toolbar", { name: "Diagram controls" })).toBeVisible();
    await expect(page.locator(".trace-map-view")).toHaveCount(0);
    await expect(page.locator(".se-atlas .brand, .se-atlas .statusbar, .se-atlas .canvas-footer")).toHaveCount(0);
    await expect(page.getByRole("navigation", { name: "Methodology aspects" })).toHaveCount(0);
    if (view === "trace") {
      await expect(page.getByTestId("trace-workspace")).toBeVisible();
    } else {
      await expect(page.getByTestId("canvas")).toBeVisible();
      await expect(page.getByTestId("trace-workspace")).toBeHidden();
    }
  };

  await expectTile("atlas");
  await tracing.click();
  await expectTile("trace");
  await atlas.click();
  await expectTile("atlas");
  const mounts = await page.evaluate(() => (window as any).__atlasEmbeddingTest.mounts);

  await page.goBack();
  await expectTile("trace");
  await page.goBack();
  await expectTile("atlas");
  expect(await page.evaluate(() => (window as any).__atlasEmbeddingTest.mounts)).toBe(mounts);
  await page.goBack();
  await expect(page).toHaveURL(previousSection);
  await expect(page.getByTestId("view-run-image")).toBeVisible();
  await expect(page.getByTestId("axis-time-run")).toHaveAttribute("aria-selected", "true");
  await expect(page.getByTestId("axis-view-lifecycle")).toHaveAttribute("aria-selected", "true");
});
