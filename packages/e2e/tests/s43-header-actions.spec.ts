import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl, openView } from "./helpers.js";

/**
 * S43 — header actions of the main page (SCR-006): «Report bug» and
 * «Reengineer» sit next to the Breakpoint button on the time×media axis
 * cells, each opens its form, and the header has a reference screenshot.
 * Both buttons are header actions the cycle plugin registers, so the tests run
 * in the plugin fixture (global-setup loads this checkout's `plugins/`) and are
 * skipped on an OSS-only tree. The actions sit in the slim toolbar (WID-056).
 *
 * @implements WID-027
 * @implements WID-093
 * @implements WID-056
 */
const CYCLE_PLUGIN = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "..", "..", "plugins", "cycle");
test.skip(!fs.existsSync(CYCLE_PLUGIN), "header actions come from the cycle plugin, absent on an OSS-only tree");

const cells = [
  { time: "design", media: "text" },
  { time: "design", media: "image" },
  { time: "run", media: "text" },
];

for (const cell of cells) {
  test(`S43 header shows Report bug and Reengineer next to Breakpoint: ${cell.time} × ${cell.media} @header-actions`, async ({ page }, testInfo) => {
    // @implements WID-027#AC-3
    // The header reference includes the pipeline chip, whose live lifecycle
    // and elapsed time otherwise depend on when the stand finished starting.
    await page.addInitScript(() => {
      const realFetch = window.fetch.bind(window);
      window.fetch = async (input, init) => {
        if (String(input).endsWith("/mcp") && typeof init?.body === "string") {
          const request = JSON.parse(init.body);
          if (request.method === "tools/call" && request.params?.name === "pipeline_status") {
            return new Response(JSON.stringify({ jsonrpc: "2.0", id: request.id, result: {
              content: [{ type: "text", text: JSON.stringify({ engine_running: false, roles: {} }) }],
            } }), { headers: { "Content-Type": "application/json" } });
          }
        }
        return realFetch(input, init);
      };
    });
    await openElementViewByUrl(page, { elementId: "MOD-1", time: cell.time, media: cell.media, window: "7d" });
    const header = page.locator('[data-spec-id="WID-056"]');
    const breakpoint = page.locator('[data-testid="breakpoint-button"]');
    const reportBug = header.locator('[data-testid="report-bug-button"]');
    const reengineer = header.locator('[data-testid="reengineer-shortcut"]');
    // WID-022: the breakpoint control is a floating widget, not a header action.
    await expect(header.locator('[data-testid="breakpoint-button"]')).toHaveCount(0);
    await expect(breakpoint).toBeVisible();
    // REQ-176: a view that hosts its own toolbar (Atlas, media=image) keeps the header actions behind "More controls"; the menu closes on any outside click.
    const more = header.getByRole("button", { name: "More controls" });
    const reveal = async () => {
      if ((await more.count()) > 0 && !(await reportBug.isVisible())) await more.click();
    };
    await reveal();
    await expect(reportBug).toBeVisible();
    await expect(reengineer).toBeVisible();
    await expect(header.getByTestId("pipeline-indicator")).toHaveText("Pipeline stopped");

    // Report bug opens the bug form (WID-028).
    await reportBug.click();
    const bugForm = page.locator('[data-testid="report-bug-form"]');
    await expect(bugForm).toBeVisible();
    for (const id of ["title", "description", "severity"]) {
      await expect(bugForm.locator(`[data-testid="report-bug-${id}"]`)).toBeVisible();
    }
    await expect(bugForm.getByLabel("About (optional)")).toBeVisible();
    await page.getByRole("dialog", { name: "Report bug" }).getByRole("button", { name: "Close" }).click();
    await expect(bugForm).toHaveCount(0);

    // Reengineer opens the reengineer form.
    await reveal();
    await reengineer.click();
    const reengineerForm = page.getByRole("dialog", { name: "Reengineer from code" });
    await expect(reengineerForm).toBeVisible();
    // The screenshot is of the toolbar alone, never under the form's backdrop.
    await reengineerForm.getByRole("button", { name: "Close" }).click();
    await expect(reengineerForm).toHaveCount(0);
    // WID-056: nor with the "More controls" menu open over it — its items (the pipeline chip) change from run to run.
    if ((await more.count()) > 0 && (await more.getAttribute("aria-expanded")) === "true") await more.click();
    await expect(header.locator(".slim-toolbar-more-list")).toBeHidden();

    // @implements WID-027#AC-3
    // @implements WID-027#AC-4
    // Wait for the hosted controls before positioning the pointer: Atlas can
    // still resize the header after the forms have closed in an isolated run.
    if (cell.media === "image") {
      const atlasControls = header.getByRole("toolbar", { name: "Diagram controls" });
      await expect(atlasControls.getByRole("button", { name: "Remove question context" })).toBeVisible();
      await expect(atlasControls.getByTestId("voice-message")).toBeVisible();
    }
    // Clear the modal's restored focus; the collapsed reference shows the
    // closed "More controls" toggle hovered after it was clicked.
    await page.mouse.move(0, page.viewportSize()!.height - 1);
    await header.evaluate((toolbar) => {
      const focused = document.activeElement;
      if (focused instanceof HTMLElement && toolbar.contains(focused)) focused.blur();
    });
    if ((await more.count()) > 0) await more.hover();
    // @implements WID-027#AC-3
    // @implements WID-027#AC-4
    // Keep the reference hover appearance without letting its delayed tooltip
    // overlap the Atlas header between the evidence and comparison captures.
    // Not by Escape: it also clears the element selection (COM-2323), which
    // changes the header under reference. The tooltip layer has its own event.
    await page.evaluate(() => document.dispatchEvent(new CustomEvent("spec-editor:tooltip-hide")));
    await expect(page.getByRole("tooltip")).toBeHidden();
    await expect(page.getByTestId("selected-element-chip")).toHaveCount(1);
    // @implements WID-027#AC-4
    const evidence = testInfo.outputPath(`header-actions-${cell.time}-${cell.media}.png`);
    await header.screenshot({ path: evidence });
    await testInfo.attach(`header-actions-${cell.time}-${cell.media}`, { path: evidence, contentType: "image/png" });
    await expect(header).toHaveScreenshot(`header-actions-${cell.time}-${cell.media}.png`);
  });
}

for (const view of ["diagram", "trace"] as const) {
  test(`S43 ${view} view offers Reengineer only through the header button @header-reengineer-no-view-tool`, async ({ page }) => {
    await openView(page, view);
    const header = page.locator('[data-spec-id="WID-056"]');
    const more = header.getByRole("button", { name: "More controls" });
    if ((await more.count()) > 0 && !(await header.locator('[data-testid="reengineer-shortcut"]').isVisible())) await more.click();
    // One entry in the whole page: the header action; the view bar carries none.
    await expect(page.locator('[data-testid="reengineer-shortcut"]')).toHaveCount(1);
    await expect(header.locator('[data-testid="reengineer-shortcut"]')).toHaveCount(1);
    await expect(page.locator(".slim-toolbar-view-tools").getByText(/Reengineer/)).toHaveCount(0);
    await header.locator('[data-testid="reengineer-shortcut"]').click();
    await expect(page.getByRole("dialog", { name: "Reengineer from code" })).toBeVisible();
  });
}

test("S43 slim toolbar sits top-right of the main column, no app bar, each action once @header-actions-layout", async ({ page }) => {
  await openElementViewByUrl(page, { elementId: "MOD-1", time: "design", media: "text", window: "7d" });
  // WID-056: the app bar is gone.
  await expect(page.locator(".appbar-shell")).toHaveCount(0);
  await expect(page.locator(".appbar-actions")).toHaveCount(0);
  const header = page.locator('[data-spec-id="WID-056"]');
  await expect(header).toHaveCount(1);
  const box = (await header.boundingBox())!;
  const viewport = page.viewportSize()!;
  expect(box.y).toBeLessThanOrEqual(8);
  // Right-aligned: the toolbar's right edge reaches the viewport's right edge.
  expect(box.x + box.width).toBeGreaterThanOrEqual(viewport.width - 8);
  // Each action once on the page (behind "More controls" when the toolbar collapses).
  const more = header.getByRole("button", { name: "More controls" });
  if ((await more.count()) > 0 && !(await header.locator('[data-testid="report-bug-button"]').isVisible())) await more.click();
  await expect(page.locator('[data-testid="report-bug-button"]')).toHaveCount(1);
  await expect(page.locator('[data-testid="reengineer-shortcut"]')).toHaveCount(1);
  // The Breakpoint widget floats outside the toolbar.
  await expect(header.locator('[data-testid="breakpoint-button"]')).toHaveCount(0);
});
