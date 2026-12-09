import { expect, type Page } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl } from "./helpers.js";

import { atlasFixture } from "./atlas-fixture.js";

/** @implements REQ-180 — initialView, tile/address sync, onViewChange, older-bundle notice. */

const metrics = (page: Page) => page.evaluate(() => (window as any).__atlasEmbeddingTest);
// Prepared controls live in the "More canvas tools" menu; open it when the group is not shown.
const representation = (page: Page) => page.getByRole("group", { name: "Representation", exact: true });
async function openRepresentation(page: Page) {
  if (!(await representation(page).isVisible())) await page.getByRole("button", { name: "More canvas tools", exact: true }).click();
  return representation(page);
}

/** @implements REQ-200 — prepared traces must not block the main Model path. */
test("Model opens and selects an element while the traces catalogue is pending @atlas-initial-view @atlas-model-startup", async ({ page }) => {
  await atlasFixture(page, { pendingPrepared: true });
  await openElementViewByUrl(page, { time: "design", media: "image", view: "atlas" });
  const canvas = page.getByTestId("canvas");
  await expect(canvas).toHaveAttribute("data-layout-state", "ready", { timeout: 30_000 });
  await expect(canvas).toHaveAttribute("data-camera-state", "ready");
  await page.locator(".tree-search input").fill("MOD");
  await page.locator('.element-item[data-element-id="MOD-1"]').click();
  await expect(page.getByRole("complementary", { name: "Selection inspector" }).locator(".selected-id")).toHaveText("MOD-1");
  await expect(page.getByTestId("element-MOD-1")).toBeInViewport();
  await expect(page.getByTestId("atlas-edit-toggle").getByRole("switch", { name: "Edit", exact: true })).not.toBeChecked();
});

test("Traces launches a catalogue view; tiles and internal switches follow history without remounting @atlas-initial-view @design-graph-traces-model @design-graph-two-views", async ({ page }) => {
  await atlasFixture(page, { prepared: true });
  await page.addInitScript(() => localStorage.setItem("specEditor.treeFilter", "MOD")); // WID-126: Traces needs a selection or a filter
  await openElementViewByUrl(page, { time: "design", media: "image", view: "trace" });
  await expect(page.getByTestId("trace-workspace")).toBeVisible({ timeout: 30_000 });
  await expect(page.getByTestId("prepared-investigation")).toHaveAttribute("data-view-id", "fixture-prepared-traces");
  await expect(page.getByTestId("axis-view-trace")).toHaveAttribute("aria-selected", "true");
  await expect(page.locator("#atlas-toolbar-host")).toBeVisible();
  await expect(page.locator(".trace-map-view")).toHaveCount(0);
  expect((await metrics(page)).launches).toEqual([{ viewId: "fixture-prepared-traces", representation: "traces" }]);

  await page.getByTestId("axis-view-atlas").click();
  await expect(page).toHaveURL(/view=atlas/);
  await expect(page.getByTestId("trace-workspace")).toBeHidden();
  await expect((await openRepresentation(page)).getByRole("button", { name: "Knowledge map", exact: true })).toHaveAttribute("aria-pressed", "true");
  await page.getByTestId("axis-view-trace").click();
  await expect(page).toHaveURL(/view=trace/);
  await expect(page.getByTestId("trace-workspace")).toBeVisible();
  await page.goBack();
  await expect(page).toHaveURL(/view=atlas/);
  await expect(page.getByTestId("trace-workspace")).toBeHidden();
  await page.goForward();
  await expect(page).toHaveURL(/view=trace/);
  await expect(page.getByTestId("trace-workspace")).toBeVisible();

  await (await openRepresentation(page)).getByRole("button", { name: "Knowledge map", exact: true }).click();
  await expect(page).toHaveURL(/view=atlas/);
  await expect(page.getByTestId("axis-view-atlas")).toHaveAttribute("aria-selected", "true");
  await (await openRepresentation(page)).getByRole("button", { name: "Scenario traces", exact: true }).click();
  await expect(page).toHaveURL(/view=trace/);
  await expect(page.getByTestId("trace-workspace")).toBeVisible();
  const recorded = await metrics(page);
  expect(recorded.mounts).toBe(1);
  expect(recorded.unmounts).toBe(0);
  expect(recorded.changes).toEqual([
    { viewId: "fixture-prepared-traces", representation: "traces" },
    { viewId: "fixture-prepared-traces", representation: "map" },
    { viewId: "fixture-prepared-traces", representation: "traces" },
  ]);
  await test.info().attach("atlas-tracing", { body: await page.screenshot(), contentType: "image/png" });
});

test("Model opens the default view; Traces opens another prepared view with a remount @atlas-initial-view @design-graph-two-views", async ({ page }) => {
  await atlasFixture(page, { prepared: true });
  await page.addInitScript(() => localStorage.setItem("specEditor.treeFilter", "MOD")); // WID-126: Traces needs a selection or a filter
  await openElementViewByUrl(page, { time: "design", media: "image", view: "atlas" });
  await expect(page.getByTestId("canvas")).toBeVisible({ timeout: 30_000 });
  await expect(page.getByTestId("prepared-investigation")).toHaveCount(0);
  expect((await metrics(page)).launches).toEqual([{}]);
  await page.getByTestId("axis-view-trace").click();
  await expect(page.getByTestId("trace-workspace")).toBeVisible();
  expect((await metrics(page)).mounts).toBe(2);
  expect((await metrics(page)).unmounts).toBe(1);
});

test("unavailable traces resolve to map, synchronize the tile and show a dismissible report @atlas-initial-view", async ({ page }) => {
  // The host supplies a real Traces catalogue now, so the unavailable case needs a host without one.
  await atlasFixture(page, { untraced: true });
  await page.addInitScript(() => localStorage.setItem("specEditor.treeFilter", "MOD")); // WID-126: Traces needs a selection or a filter
  await openElementViewByUrl(page, { time: "design", media: "image", view: "trace" });
  await expect(page.getByTestId("canvas")).toBeVisible({ timeout: 30_000 });
  await expect(page.getByTestId("host-view-report")).toContainText("unavailable");
  await expect(page).toHaveURL(/view=atlas/);
  await expect(page.getByTestId("axis-view-atlas")).toHaveAttribute("aria-selected", "true");
  await page.getByRole("button", { name: "Dismiss view report", exact: true }).click();
  await expect(page.getByTestId("host-view-report")).toHaveCount(0);
  expect((await metrics(page)).mounts).toBe(1);
});

test("older bundle keeps Traces open and shows a dismissible header notice @atlas-traces-notice @design-graph-two-views", async ({ page }) => {
  await atlasFixture(page, { older: true });
  await page.addInitScript(() => localStorage.setItem("specEditor.treeFilter", "MOD")); // WID-126: Traces needs a selection or a filter
  await openElementViewByUrl(page, { time: "design", media: "image", view: "trace" });
  await expect(page.getByTestId("canvas")).toBeVisible({ timeout: 30_000 });
  const notice = page.locator("#atlas-toolbar-host").getByTestId("atlas-traces-notice");
  await expect(notice).toContainText("Traces view needs plugin ≥ 0.2.0");
  await expect(page.locator(".trace-map-view")).toHaveCount(0);
  await expect(page).toHaveURL(/view=trace/);
  expect((await metrics(page)).launches).toEqual([null]);
  await test.info().attach("older-atlas-notice", { body: await page.screenshot(), contentType: "image/png" });
  await page.getByTestId("atlas-traces-notice-dismiss").click();
  await expect(notice).toHaveCount(0);
  await page.getByTestId("axis-view-atlas").click();
  await expect(page).toHaveURL(/view=atlas/);
  await page.getByTestId("axis-view-trace").click();
  await expect(page).toHaveURL(/view=trace/);
  // REQ-183: the notice is dismissed once per page, so re-entering Traces keeps it hidden.
  await expect(page.getByTestId("canvas")).toBeVisible();
  await expect(notice).toHaveCount(0);
});

test("old TraceMapView is registered only for Run × image @tracemap-run-image-only @design-graph-two-views", async ({ page }) => {
  await atlasFixture(page, { prepared: true });
  await openElementViewByUrl(page, { time: "run", media: "image", view: "lifecycle", elementId: "MOD-1" });
  await expect(page.getByTestId("view-run-image")).toBeVisible();
  await expect(page.getByTestId("view-trace")).toBeVisible();
  await page.addInitScript(() => localStorage.setItem("specEditor.treeFilter", "MOD")); // WID-126: Traces needs a selection or a filter
  await openElementViewByUrl(page, { time: "design", media: "image", view: "trace" });
  await expect(page.getByTestId("trace-workspace")).toBeVisible({ timeout: 30_000 });
  await expect(page.locator(".trace-map-view")).toHaveCount(0);
  await expect(page.getByTestId("view-run-image")).toHaveCount(0);
  await page.getByTestId("axis-view-atlas").click();
  await expect(page.getByTestId("canvas")).toBeVisible();
  await expect(page.locator(".trace-map-view")).toHaveCount(0);
});
