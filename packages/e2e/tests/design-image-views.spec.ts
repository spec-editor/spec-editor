import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { mcpCallTool, openElementViewByUrl, readPorts, step } from "./helpers.js";

/**
 * WID-081 AC-5 — with the modules aspect selected, the design × image view
 * selector offers the aspect overview next to the Atlas diagram; the overview
 * tab draws only the modules top-level elements, with the treemap (WID-083)
 * beneath it. The console guard fails the test on any console error.
 *
 * @implements WID-081
 */
const ROOT = '[data-spec-id="WID-081"]';
const NODE = '[data-testid="aspect-overview-node"]';

test("WID-081 design x image with modules selected offers the overview and draws only modules top-level nodes @design-image-views @aspect-overview", async ({ page }) => {
  const listed = JSON.parse(await mcpCallTool(readPorts().mcpPort, "list_aspect", { aspect_name: "modules" })) as {
    elements: Array<{ id: string; parent: string | null }>;
  };
  const moduleIds = new Set(listed.elements.map((e) => e.id));
  const topLevel = new Set(listed.elements.filter((e) => !e.parent || !moduleIds.has(e.parent)).map((e) => e.id));
  expect(topLevel.size, "fixture has top-level modules elements").toBeGreaterThan(0);

  await openElementViewByUrl(page, { time: "design", media: "image", view: "atlas", viewTestId: "view-atlas" });
  await page.locator('[data-spec-id="WID-014"] [data-testid="tree-aspect-modules"]').click();
  const params = new URL(page.url()).searchParams;
  expect([params.get("time"), params.get("media")]).toEqual(["design", "image"]);

  const tabs = page.getByTestId("axis-switcher-view").locator('[role="tab"]:enabled');
  const labels = await tabs.allTextContents();
  expect(labels, "the view selector offers the overview").toContain("Overview");
  expect(labels, "the view selector offers the diagram").toContain("Model");

  await page.getByTestId("axis-view-overview").click();
  await expect(page.getByTestId("view-overview")).toBeVisible();
  const root = page.locator(ROOT);
  await expect(root.locator(NODE).first()).toBeVisible();
  await expect(page.locator('[data-spec-id="WID-083"]')).toBeVisible();

  await expect(root.locator(`${NODE}[data-aspect]`), "no aspect-level nodes with an aspect selected").toHaveCount(0);
  const drawn = await root.locator(`${NODE}[data-element-id]`).evaluateAll((els) =>
    els.map((el) => el.getAttribute("data-element-id") as string),
  );
  expect(drawn.length).toBeGreaterThan(0);
  for (const id of drawn) expect(topLevel.has(id), `${id} is a modules top-level element`).toBe(true);
  await step(page, null, "design-image-views-modules-overview", { description: "modules aspect overview in design × image" });
});
