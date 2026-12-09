import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl } from "./helpers.js";

/**
 * Report summary line: each number filters the table, active filters are
 * removable chips, and there is no scope paragraph.
 *
 * @implements WID-116, CON-162
 */
test("report summary numbers filter and chips remove the filter @report-summary-chips", async ({ page }, testInfo) => {
  await page.setViewportSize({ width: 1280, height: 900 });
  await openElementViewByUrl(page, { time: "design", media: "text", view: "report", viewTestId: "view-text-report" });
  const report = page.locator('[data-testid="trace-report"]');
  await expect(report.getByTestId("report-summary")).toBeVisible();
  await expect(report.getByTestId("report-summary-observed")).toBeVisible();
  await expect(report).not.toContainText("Trace scope");
  await expect(report.getByTestId("report-chip")).toHaveCount(0);
  const rows = report.getByTestId("trace-report-row");
  const initialCount = await rows.count();
  expect(initialCount).toBeGreaterThan(0);

  await report.getByTestId("report-summary-defects").click();
  await expect(report.getByTestId("report-chip")).toHaveCount(1);
  expect(await rows.count()).toBeLessThan(initialCount);
  await testInfo.attach("report-summary-chips", { body: await page.screenshot(), contentType: "image/png" });
  await report.getByTestId("report-chip").getByRole("button").click();
  await expect(report.getByTestId("report-chip")).toHaveCount(0);
  await expect(rows).toHaveCount(initialCount);

  await report.getByTestId("report-summary-observed").click();
  await expect(report.locator('[data-testid="report-chip"][data-chip="onlyUnobservedTested"]')).toHaveCount(1);
  expect(await rows.count()).toBeLessThan(initialCount);
  await report.locator('[data-testid="report-chip"][data-chip="onlyUnobservedTested"]').getByRole("button").click();
  await expect(report.getByTestId("report-chip")).toHaveCount(0);
  await expect(rows).toHaveCount(initialCount);
});
