import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl } from "./helpers.js";

/**
 * S89 — a test plugin calls `api.registerView` with `replace: ["trace",
 * "editor"]`: design × image then shows its `atlas` view instead of the two
 * replaced ones, while run × image still shows TraceMapView.
 *
 * @implements COM-1507
 * @implements COM-1530
 */
type ShellGlobal = {
  React: { createElement(type: string, props: Record<string, unknown>, ...children: unknown[]): unknown };
  api: {
    registerView(args: { sectionId: string; view: Record<string, unknown>; replace?: string[] }): void;
  };
};

test("S89 registerView with replace swaps trace and editor for atlas in design × image @register-view-replace @atlas-replaces-trace-editor", async ({ page }) => {
  await openElementViewByUrl(page, { time: "design", media: "text", view: "report", viewTestId: "view-text-report" });

  await page.evaluate(() => {
    const shell = (window as unknown as { __specEditor: ShellGlobal }).__specEditor;
    const Atlas = () => shell.React.createElement("div", { "data-testid": "view-atlas" }, "Atlas");
    shell.api.registerView({
      sectionId: "spec",
      view: { id: "atlas-probe", label: "Atlas probe", tip: "Atlas probe", component: Atlas, timeAxis: "design", mediaAxis: "image" },
      replace: ["trace", "editor"],
    });
  });

  // Open design × image (the "Graph" media tab).
  await page.getByRole("tablist", { name: "Media axis" }).getByRole("tab", { name: "Graph" }).click();
  await page.getByRole("tablist", { name: "View" }).getByRole("tab", { name: "Atlas probe" }).click();
  await expect(page.locator('[data-testid="view-atlas"]')).toBeVisible();
  await expect(page.locator('[data-testid="view-trace"]')).toHaveCount(0);

  // Same page, so the replacement stays in force: run × image renders
  // TraceMapView itself, not through the replaced `trace` view.
  await page.getByRole("tablist", { name: "Time axis" }).getByRole("tab", { name: "Run" }).click();
  await expect(page.getByTestId("view-run-image")).toBeVisible();
});
