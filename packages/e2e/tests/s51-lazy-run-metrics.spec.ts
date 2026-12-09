import { expect, type Page } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl, openView } from "./helpers.js";

/**
 * S51 — run_metrics is lazy (STE-017): no call on a page load that shows
 * another view, one call once the design × text dashboard is shown, and no
 * run_validate until the run button is pressed (COM-007).
 *
 * @implements STE-017
 * @implements COM-007
 */
function countTools(page: Page): { metrics: () => number; validate: () => number } {
  let metrics = 0;
  let validate = 0;
  page.on("request", (r) => {
    if (r.method() !== "POST" || !/mcp/i.test(r.url())) return;
    const body = r.postData() ?? "";
    if (body.includes('"run_metrics"')) metrics++;
    if (body.includes('"run_validate"')) validate++;
  });
  return { metrics: () => metrics, validate: () => validate };
}

test("S51 a non-dashboard view makes no run_metrics call @lazy-run-metrics", async ({ page }) => {
  const calls = countTools(page);
  await openView(page, "trace");
  await page.waitForTimeout(3_000);
  expect(calls.metrics()).toBe(0);
  expect(calls.validate()).toBe(0);
});

test("S51 the design x text dashboard calls run_metrics once, run_validate never @lazy-run-metrics", async ({ page }) => {
  const calls = countTools(page);
  await openElementViewByUrl(page, { elementId: "MOD-1", time: "design", media: "text", viewTestId: "element-design-text" });
  await page.locator('[data-spec-id="WID-014"] [data-testid="tree-aspect-sources"]').click();
  await expect.poll(calls.metrics, { timeout: 30_000 }).toBe(1);
  await page.waitForTimeout(2_000);
  expect(calls.metrics()).toBe(1);
  expect(calls.validate()).toBe(0);
});
