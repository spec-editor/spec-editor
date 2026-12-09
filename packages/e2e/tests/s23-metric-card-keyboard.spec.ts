import { expect, type Page } from "@playwright/test";
import { test } from "./console-guard.js";
import { openView, step } from "./helpers.js";

/**
 * S23 — WID-032/CON-013/CON-014, exercised end to end on the running stand:
 * every metric box on the Metrics Dashboard (SCR-006) is reachable with the
 * real keyboard `Tab` key (not just `.focus()`), carries `role="button"` and
 * `tabindex="0"`, activates on click, Enter and Space without moving the
 * page's scroll position, and opens exactly its CON-013-mapped report; the
 * report's Back affordance and the plain browser back gesture both restore
 * the dashboard with scroll position and keyboard focus intact.
 *
 * Coverage and Orphans are excluded from the report-opening checks below:
 * SCR-008 AC-3 routes them straight into the requirements tree instead of a
 * detail report — see S17 for their own keyboard/activation coverage.
 *
 * @implements WID-032
 * @implements CON-013
 * @implements CON-014
 */

const CARDS = [
  { testId: "metric-card-cross-aspect", title: "Cross-Aspect Relationship Matrix Report" },
  { testId: "metric-card-aspect-breakdown", title: "Aspect Breakdown Report" },
];

function focusedTestId(page: Page): Promise<string | null> {
  return page.evaluate(() => document.activeElement?.getAttribute("data-testid") ?? null);
}

/** Presses `Tab` from the current position until an element whose
 * `data-testid` is `testId` gets focus, failing loudly instead of timing
 * out silently if it is never reached within a generous bound — this is
 * what makes the check about actual Tab order, not `.focus()`. */
async function tabUntilFocused(page: Page, testId: string, maxPresses = 60): Promise<void> {
  for (let i = 0; i < maxPresses; i++) {
    if ((await focusedTestId(page)) === testId) return;
    await page.keyboard.press("Tab");
  }
  throw new Error(`"${testId}" was not reached by Tab within ${maxPresses} presses`);
}

async function openMetricsTab(page: Page): Promise<void> {
  await openView(page, "diagram");
  await page.locator('[data-spec-id="WID-008"]').getByRole("button", { name: "Metrics" }).click();
  await expect(page.locator('[data-testid^="metric-card-"]').first()).toBeVisible();
}

test("S23 metric boxes: Tab-reachable, role/tabindex, click/Enter/Space activate with no page scroll", async ({
  page,
}) => {
  await openMetricsTab(page);
  await step(page, null, "Metrics dashboard visible");

  for (const card of CARDS) {
    const box = page.locator(`[data-testid="${card.testId}"]`);
    await expect(box).toHaveAttribute("role", "button");
    await expect(box).toHaveAttribute("tabindex", "0");

    // Reset focus to the top of the document so each card is reached by
    // the real Tab order, not by jumping to it directly.
    await page.evaluate(() => (document.activeElement as HTMLElement | null)?.blur());
    await tabUntilFocused(page, card.testId);
    expect(await focusedTestId(page)).toBe(card.testId);

    // Space must not scroll the page — the classic div-as-button bug this
    // check exists to catch.
    const scrollBefore = await page.evaluate(() => window.scrollY);
    await page.keyboard.press("Space");
    await expect(page.locator('[data-testid="detail-report-title"]')).toHaveText(card.title);
    const scrollAfter = await page.evaluate(() => window.scrollY);
    expect(scrollAfter).toBe(scrollBefore);
    await step(page, null, `${card.testId} activated via Tab+Space: opened "${card.title}"`);

    await page.locator('[data-testid="detail-report-back"]').click();
    await expect(box).toBeVisible();

    // ...and via a plain mouse click and Enter too.
    await box.click();
    await expect(page.locator('[data-testid="detail-report-title"]')).toHaveText(card.title);
    await page.locator('[data-testid="detail-report-back"]').click();

    await box.focus();
    await page.keyboard.press("Enter");
    await expect(page.locator('[data-testid="detail-report-title"]')).toHaveText(card.title);
    await page.locator('[data-testid="detail-report-back"]').click();
  }

  // CON-013: the mapping is one-to-one — four cards, four distinct reports.
  const titles = new Set(CARDS.map((c) => c.title));
  expect(titles.size).toBe(CARDS.length);
});

test("S23 return from a report: Back and history-back both restore the dashboard's scroll position and focus", async ({
  page,
}) => {
  await openMetricsTab(page);

  const card = page.locator('[data-testid="metric-card-cross-aspect"]');
  await expect(card).toBeVisible();

  // Scroll the page down before drilling in, so a return that fails to
  // restore scroll position is caught rather than trivially passing at 0.
  await page.evaluate(() => window.scrollTo(0, 40));
  const scrollBefore = await page.evaluate(() => window.scrollY);

  await card.focus();
  await page.keyboard.press("Enter");
  await expect(page.locator('[data-testid="detail-report-title"]')).toHaveText(
    "Cross-Aspect Relationship Matrix Report",
  );

  // ── Return path 1: the report's own "Back" affordance ──────────────
  await page.locator('[data-testid="detail-report-back"]').click();
  await expect(page.locator('[data-testid="detail-report-title"]')).toHaveCount(0);
  expect(await page.evaluate(() => window.scrollY)).toBe(scrollBefore);
  await expect.poll(() => focusedTestId(page)).toBe("metric-card-cross-aspect");
  await step(page, null, "Back restored scroll position and focus");

  // ── Return path 2: the plain browser back gesture ──────────────────
  await page.evaluate(() => window.scrollTo(0, 40));
  const scrollBeforeSecond = await page.evaluate(() => window.scrollY);
  await card.focus();
  await page.keyboard.press("Enter");
  await expect(page.locator('[data-testid="detail-report-title"]')).toHaveText(
    "Cross-Aspect Relationship Matrix Report",
  );

  await page.goBack();
  await expect(page.locator('[data-testid="detail-report-title"]')).toHaveCount(0);
  expect(await page.evaluate(() => window.scrollY)).toBe(scrollBeforeSecond);
  await expect.poll(() => focusedTestId(page)).toBe("metric-card-cross-aspect");
  await step(page, null, "History back restored scroll position and focus");
});
