/** @implements REQ-232 — the Design × Graph tiles read Model and Traces. */
import { expect, type Page } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl } from "./helpers.js";
import { atlasFixture } from "./atlas-fixture.js";

async function shot(page: Page, name: string): Promise<void> {
  const path = test.info().outputPath(`${name}.png`);
  await page.screenshot({ path, fullPage: true });
  await test.info().attach(name, { path, contentType: "image/png" });
}

test("Design × Graph tiles read Model and Traces in label, tooltip and view title @design-graph-tile-labels", async ({ page }) => {
  test.setTimeout(120_000);
  await atlasFixture(page, { prepared: true });
  await page.setViewportSize({ width: 1440, height: 900 });
  // WID-126: Traces without an element or tree filter shows only a prompt, so scope it to MOD-1.
  await openElementViewByUrl(page, { elementId: "MOD-1", time: "design", media: "image", view: "atlas" });

  const model = page.getByTestId("axis-view-atlas");
  const traces = page.getByTestId("axis-view-trace");
  const viewTitle = page.getByTestId("axis-path").locator(".axis-chip").last();
  await expect(page.getByTestId("axis-switcher-view").getByRole("tab")).toHaveText(["Model", "Traces", "Overview"]); // WID-081 is the third tile
  await expect(model).toHaveText("Model");
  await expect(model).toHaveAttribute("data-tip", "Model");
  await expect(traces).toHaveText("Traces");
  await expect(traces).toHaveAttribute("data-tip", "Traces");
  await expect(viewTitle).toHaveText("Model");
  await expect(page.getByTestId("canvas")).toBeVisible({ timeout: 30_000 });

  await traces.click();
  await expect(page).toHaveURL(/view=trace/);
  await expect(traces).toHaveAttribute("aria-selected", "true");
  await expect(page.getByTestId("view-trace")).toBeVisible({ timeout: 30_000 });
  await expect(page.getByTestId("trace-workspace")).toBeVisible();
  await expect(viewTitle).toHaveText("Traces");
  await page.setViewportSize({ width: 860, height: 900 });
  await expect(viewTitle).toBeVisible();
  await expect(viewTitle).toHaveText("Traces");
  await page.setViewportSize({ width: 1440, height: 900 });
  await model.click();
  await expect(page).toHaveURL(/view=atlas/);
  await expect(model).toHaveAttribute("aria-selected", "true");
  await expect(page.getByTestId("canvas")).toBeVisible();
  await expect(page.getByTestId("trace-workspace")).toBeHidden();
  await expect(viewTitle).toHaveText("Model");
  await page.setViewportSize({ width: 860, height: 900 });
  await expect(viewTitle).toBeVisible();
  await expect(viewTitle).toHaveText("Model");
  await page.setViewportSize({ width: 1440, height: 900 });

  const tabs = page.getByTestId("axis-switcher-view");
  for (const old of ["Tracing", "Atlas", "Editor", "Trace map"]) {
    await expect(tabs).not.toContainText(old);
    await expect(page.locator(`[data-axis-cell="3"][data-tip="${old}"]`)).toHaveCount(0);
  }
  await shot(page, "design-graph-tile-labels");
});
