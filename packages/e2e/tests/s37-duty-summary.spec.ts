import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { openView, readPorts, step } from "./helpers.js";

/**
 * S37 — COM-356.render_duty_summary: the panel lives in the Inbox header only,
 * shows the summary sections with an explicit no-events mark, and uses the
 * app's styled controls. COM-356 is a component, so (REQ-006) the panel is
 * found by its `duty-summary-panel` test id, not by a `data-spec-id`.
 *
 * @implements COM-356
 * @implements REQ-102
 */
test("S37 duty summary in the Inbox header @duty-summary", async ({ page }) => {
  await openView(page, "inbox");
  const panel = page.getByTestId("duty-summary-panel").first();
  await expect(panel).toBeVisible();

  const since = panel.locator('[data-testid="duty-summary-since"]');
  const until = panel.locator('[data-testid="duty-summary-until"]');
  const load = panel.locator('[data-testid="duty-summary-load"]');
  await expect(since).toBeVisible();

  // Styled controls: same font stack as the page, no default white background.
  const bodyFont = await page.evaluate(() => getComputedStyle(document.body).fontFamily);
  expect(await since.evaluate((el) => getComputedStyle(el).fontFamily)).toBe(bodyFont);
  expect(await load.evaluate((el) => getComputedStyle(el).fontFamily)).toBe(bodyFont);
  expect(await load.evaluate((el) => getComputedStyle(el).backgroundColor)).not.toBe("rgb(239, 239, 239)");

  // Far-past interval with no journal records: explicit no-events mark.
  await since.fill("2000-01-01T00:00");
  await until.fill("2000-01-02T00:00");
  await load.click();
  await expect(panel.locator('[data-testid="duty-summary-no-events"]')).toBeVisible();

  // Every rendered section is a card with a heading.
  const sections = panel.locator('[data-testid^="duty-summary-section-"]:not([data-testid$="-empty"])');
  for (let i = 0; i < (await sections.count()); i++) {
    await expect(sections.nth(i).locator("h4")).not.toBeEmpty();
  }
  await step(page, null, "duty-summary", { description: "duty summary panel" });

  // Never in the run x text column.
  await page.goto(`${readPorts().baseUrl}?time=run&media=text&window=24h`, { waitUntil: "load" });
  await expect(page.getByTestId("duty-summary-panel")).toHaveCount(0);
});
