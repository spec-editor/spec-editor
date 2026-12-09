import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl, openView } from "./helpers.js";

/** @implements SRC-1256 */
test("SRC-1256 screens keep their title in the shell header", async ({ page }) => {
  for (const screen of [
    { view: "inbox", time: "run", media: "text", title: "Inbox" },
    { view: "report", time: "design", media: "text", title: "Report" },
    { view: "timeline", time: "design", media: "dynamic", title: "Agents" },
    { view: "delivery", time: "design", media: "dynamic", title: "Delivery" },
    { view: "run-events", time: "run", media: "dynamic", title: "Events" },
    { view: "interaction", time: "design", media: "dynamic", title: "Interaction" },
    { view: "diagram", time: "design", media: "text", title: "Spec" },
  ]) {
    await openElementViewByUrl(page, screen);
    // CON-149: the header row carries the view's question line, not a screen name.
    const title = page.locator('.slim-toolbar [data-spec-id="CON-149"]');
    await expect(title).toContainText("?");
    await expect(title).toBeVisible();
    await expect(page.locator('.main-body [data-testid="screen-title"]')).toHaveCount(0);
    const header = (await page.locator(".slim-toolbar").boundingBox())!;
    const box = (await title.boundingBox())!;
    expect(box.y).toBeGreaterThanOrEqual(header.y);
    expect(box.y + box.height).toBeLessThanOrEqual(header.y + header.height);
  }
});

/** @implements SRC-1256 */
test("SRC-1256 detail reports use the shell title row and Back restores it", async ({ page }) => {
  await openView(page, "diagram");
  await page.locator('[data-spec-id="WID-008"]').getByRole("button", { name: "Metrics", exact: true }).click();
  const screenTitle = page.getByTestId("screen-title");
  await expect(screenTitle.locator('[data-spec-id="CON-149"]')).toBeVisible();

  for (const report of [
    { card: "metric-card-cross-aspect", title: "Cross-Aspect Relationship Matrix Report" },
    { card: "metric-card-aspect-breakdown", title: "Aspect Breakdown Report" },
  ]) {
    const card = page.getByTestId(report.card);
    await card.click();
    await expect(screenTitle.getByTestId("detail-report-title")).toHaveText(report.title);
    await expect(page.locator('.main-body [data-testid="detail-report-title"]')).toHaveCount(0);
    await expect(page.locator('.main-body [data-testid="detail-report-back"]')).toHaveCount(0);
    // The report's only row is its body; no title row precedes it.
    await expect(page.getByTestId("detail-report").locator(":scope > div")).toHaveCount(1);
    await screenTitle.getByTestId("detail-report-back").click();
    await expect(screenTitle.locator('[data-spec-id="CON-149"]')).toBeVisible();
    await expect(card).toBeFocused();
  }
});
