import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl } from "./helpers.js";

/**
 * The host snapshot carries run-time operation events, so the Traces tile opens
 * traces on the project overview without the unavailable message or a fallback to map.
 *
 * @implements REQ-233
 */
test("traces tile opens traces on the project overview @atlas-traces-overview", async ({ page }) => {
  test.setTimeout(120_000);
  const consoleErrors: string[] = [];
  page.on("console", (msg) => { if (msg.type() === "error") consoleErrors.push(msg.text()); });
  page.on("pageerror", (err) => consoleErrors.push(String(err)));

  await page.setViewportSize({ width: 1440, height: 900 });
  await openElementViewByUrl(page, { elementId: "MOD-1", time: "design", media: "image", view: "trace" });

  // Wait for the requested representation, including prepared-view validation.
  // The Atlas root also exists while its browser core is still initializing.
  // Host selection synchronization also runs when the main layout finishes.
  const canvas = page.getByTestId("view-trace").getByTestId("canvas");
  await expect(canvas).toHaveAttribute("data-layout-state", "ready", { timeout: 30_000 });
  const workspace = page.getByTestId("view-trace").getByTestId("trace-workspace");
  await expect(workspace).toBeVisible({ timeout: 30_000 });
  await expect(workspace.getByTestId("trace-card-MOD-1")).toBeVisible();

  // Exercise a tile switch as well as the direct traces URL.
  await page.getByTestId("axis-view-atlas").click();
  await expect(page.getByTestId("view-atlas").getByTestId("canvas")).toBeVisible();
  const tile = page.getByTestId("axis-view-trace");
  await tile.click();
  await expect(tile).toHaveAttribute("aria-selected", "true");
  await expect(page).toHaveURL(/view=trace/);
  await expect(canvas).toHaveAttribute("data-layout-state", "ready", { timeout: 30_000 });
  await expect(workspace).toBeVisible({ timeout: 30_000 });
  await expect(workspace.getByTestId("trace-card-MOD-1")).toBeVisible();

  await expect(page.getByTestId("atlas-traces-notice")).toHaveCount(0);
  await expect(page.getByText(/traces.*unavailable|unavailable.*traces/i)).toHaveCount(0);
  await expect(page).not.toHaveURL(/view=atlas/);
  await expect(page.getByTestId("axis-view-atlas")).not.toHaveAttribute("aria-selected", "true");
  expect(consoleErrors).toEqual([]);

  await page.screenshot({ path: test.info().outputPath("atlas-traces-overview.png") });
  await test.info().attach("atlas-traces-overview", { path: test.info().outputPath("atlas-traces-overview.png"), contentType: "image/png" });
});
