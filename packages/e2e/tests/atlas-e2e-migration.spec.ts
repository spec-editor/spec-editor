import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl, step } from "./helpers.js";

/**
 * Atlas e2e migration at 1440×900 (REQ-154): once the atlas takes
 * design × image through `api.registerView` with `replace: ["trace",
 * "editor"]`, that cell shows the atlas and neither replaced view; the trace
 * report moved to design × text; run × image keeps TraceMapView unchanged.
 *
 * The per-spec removal decisions and destinations of retained behaviour
 * are recorded beside the SRC-539 migration list in
 * aspects/non_functional/REQ-154.md (REQ-206). Atlas editing, notation and
 * branching coverage lives in the host and Codex plugin suites named there;
 * the tests below cover shell registration and plugin loading only.
 *
 * @implements REQ-154
 * @implements REQ-206
 */
type ShellGlobal = {
  React: { createElement(type: string, props: Record<string, unknown>, ...children: unknown[]): unknown };
  api: {
    registerView(args: { sectionId: string; view: Record<string, unknown>; replace?: string[] }): void;
  };
};

test("Model on design × image, report in design × text, run × image unchanged @atlas-e2e-migration", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await openElementViewByUrl(page, { time: "design", media: "text", view: "report", viewTestId: "view-text-report" });
  await expect(page.locator('[data-testid="trace-report"]')).toBeVisible();

  await page.evaluate(() => {
    const shell = (window as unknown as { __specEditor: ShellGlobal }).__specEditor;
    const Atlas = () => shell.React.createElement("div", { "data-testid": "view-atlas" }, "Model");
    shell.api.registerView({
      sectionId: "spec",
      // The real Atlas is already loaded. Replace it with a distinct probe id
      // so this tests replacement rather than rejecting a duplicate registration.
      view: { id: "atlas-migration-probe", label: "Atlas migration probe", tip: "Model", component: Atlas, timeAxis: "design", mediaAxis: "image" },
      replace: ["atlas", "trace", "editor"],
    });
  });

  await page.getByRole("tablist", { name: "Media axis" }).getByRole("tab", { name: "Graph" }).click();
  await page.getByRole("tablist", { name: "View" }).getByRole("tab", { name: "Atlas migration probe" }).click();
  await expect(page.locator('[data-testid="view-atlas"]')).toBeVisible();
  await expect(page.locator('[data-testid="view-trace"]')).toHaveCount(0);
  await expect(page.locator('[data-testid="view-editor"]')).toHaveCount(0);
  await expect(page.locator('[data-testid="trace-report"]')).toHaveCount(0);
  await step(page, null, "Model on design × image");

  await page.getByRole("tablist", { name: "Time axis" }).getByRole("tab", { name: "Run" }).click();
  await expect(page.getByTestId("view-run-image")).toBeVisible();
  await step(page, null, "TraceMapView on run × image");
});

/**
 * COM-1506: the Atlas bundle reads `window.__specEditor.xyflow` while loading; the host defines it as the
 * same module as `ui.reactFlow`, so the plugin loads and no plugin UI load error is shown.
 *
 * @implements COM-1506
 * @implements COM-1530
 */
test("atlas plugin loads against the host shell global @atlas-plugin-loads", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await openElementViewByUrl(page, { time: "design", media: "image" });
  const shared = await page.evaluate(() => {
    const shell = (window as unknown as { __specEditor: { xyflow?: unknown; ui: { reactFlow?: unknown } } }).__specEditor;
    return shell.xyflow !== undefined && shell.xyflow === shell.ui.reactFlow;
  });
  expect(shared).toBe(true);
  await expect(page.locator('[data-testid="plugin-load-notices"]')).toHaveCount(0);
  await expect(page.locator('[data-testid="canvas"]').first()).toBeVisible();
  await expect(page.locator(".react-flow").first()).toBeVisible();
  const node = page.locator(".react-flow__node").first();
  await expect(node).toBeVisible();
  await node.click();
  await expect(page.locator(".react-flow__node.selected")).toHaveCount(1);
  await step(page, null, "Model root with React Flow canvas on design × image");
});
