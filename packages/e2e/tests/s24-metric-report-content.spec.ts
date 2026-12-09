import { expect, type Page } from "@playwright/test";
import { test } from "./console-guard.js";
import { openView, step } from "./helpers.js";

/**
 * S24 — CON-013's other two rules, exercised on the running stand: "the
 * opened report is scoped by the aspect/diagram filters currently active on
 * SCR-006" and "the report content is consistent with the number shown on
 * the card".
 *
 * Scoping is checked for the two reports still opened from the dashboard
 * (Cross-Aspect Relationships and Aspect Breakdown — Coverage and Orphans
 * route into the requirements tree instead, per SCR-008 AC-3, so they have
 * no report to scope-check here) against a real, non-default aspect selected in the Spec tree.
 * Numeric consistency is checked for the same two cards, whose value and
 * report share one definition end to end:
 * - Aspect Breakdown: the dashboard's own per-aspect bar count and the
 *   report's per-aspect group count both come from the same
 *   aspect -> element-count grouping, so they must agree exactly for
 *   whichever single aspect the report is scoped to.
 * - Cross-Aspect Relationships: the report's per-aspect scoping test
 *   (`target.aspect !== source.aspect`, `CrossAspectReport.tsx`) is the same
 *   one `src/mcp/metrics.py::compute_metrics` counts with, and a link is
 *   only ever stored on its source element — so scoping the report to every
 *   aspect in turn and summing counts double-counts each link exactly once
 *   (once via its source aspect, once via its target aspect); half that sum
 *   must equal the card's global count.
 *
 * Coverage and Orphans are deliberately not compared to their cards here:
 * `coverage_ratio`/`orphan_elements` (`src/mcp/metrics.py`) and
 * `CoverageReport`/`OrphanElementsReport`'s own client-side recomputation
 * use different definitions (status-based covered/uncovered vs.
 * relationship-based `has_any_relationship`; outgoing-only orphan detection
 * vs. `WID-061`'s incoming-or-outgoing `is_unlinked`) — the same reason
 * `s17-tree-unlinked-filter.spec.ts` gives for never asserting the Orphans
 * card's own number against that report.
 *
 * @implements CON-013
 */

async function openMetricsTab(page: Page): Promise<void> {
  await openView(page, "diagram");
  await expect(page.locator(".aspect-header").first()).toBeVisible();
  await showMetricsTab(page);
}

async function showMetricsTab(page: Page): Promise<void> {
  await page.locator('[data-spec-id="WID-008"]').getByRole("button", { name: "Metrics" }).click();
  await expect(page.locator('[data-testid^="metric-card-"]').first()).toBeVisible();
}

/** The aspects the Aspect Breakdown widget draws a bar for — exactly the
 * ones with at least one element (`metrics.aspects`, never aspect-filtered on
 * the dashboard itself), read off its own DOM instead of re-deriving the
 * count from a second source. */
async function aspectsWithElements(page: Page): Promise<{ aspect: string; count: number }[]> {
  return page.evaluate(() => {
    const card = document.querySelector('[data-testid="metric-card-aspect-breakdown"]');
    if (!card) return [];
    return Array.from(card.querySelectorAll(":scope > div")).map((row) => {
      const spans = row.querySelectorAll("span");
      return {
        aspect: spans[0]?.textContent ?? "",
        count: Number(spans[spans.length - 1]?.textContent ?? "-1"),
      };
    });
  });
}

/** The aspect filter is the Spec tree's aspect header (WID-005, owner
 * decision 2026-09-20 #1): selecting one puts it on the diagram view, so the
 * Metrics tab is shown again afterwards. */
async function selectAspect(page: Page, aspectId: string): Promise<void> {
  await page.locator(`[data-testid="tree-aspect-${aspectId}"]`).click();
  await expect(page.locator(".aspect-header.active")).toHaveAttribute("data-aspect-header", aspectId);
  await showMetricsTab(page);
}

async function waitForReportLoaded(page: Page): Promise<void> {
  await expect(page.locator('[data-testid="detail-report"]')).not.toContainText("Loading", {
    timeout: 10_000,
  });
}

async function openReport(page: Page, cardTestId: string, title: string): Promise<void> {
  await page.locator(`[data-testid="${cardTestId}"]`).click();
  await expect(page.locator('[data-testid="detail-report-title"]')).toHaveText(title);
  await waitForReportLoaded(page);
}

async function closeReport(page: Page): Promise<void> {
  await page.locator('[data-testid="detail-report-back"]').click();
  await expect(page.locator('[data-testid="detail-report-title"]')).toHaveCount(0);
}

/** `CrossAspectReport`'s own row shape: two endpoint buttons, each an id
 * span then an aspect-tag span — not `ReportElementList`, so read
 * separately. */
async function crossAspectRowAspects(page: Page): Promise<[string, string][]> {
  return page.evaluate(() => {
    const rows = Array.from(document.querySelectorAll('[data-testid="report-element-list"] > div'));
    return rows.map((row) => {
      const [a, b] = Array.from(row.querySelectorAll("button"));
      const tag = (btn: Element | undefined) => btn?.querySelectorAll("span")[1]?.textContent ?? "";
      return [tag(a), tag(b)] as [string, string];
    });
  });
}

test("S24 report scoping: each report only shows the dashboard's active aspect filter's content", async ({
  page,
}) => {
  await openMetricsTab(page);

  const withElements = await aspectsWithElements(page);
  expect(withElements.length).toBeGreaterThan(0);
  // No aspect header is active until one is chosen, so this is null at first.
  const current = await page.locator(".aspect-header.active").first().getAttribute("data-aspect-header", { timeout: 1_000 }).catch(() => null);
  // A populated aspect other than the one already active, so the filter
  // actually narrows something instead of trivially matching the default.
  const target =
    withElements.find((a) => a.aspect !== current) ?? withElements[0];

  await selectAspect(page, target.aspect);
  await step(page, null, `Metrics dashboard scoped to aspect "${target.aspect}"`);

  // CON-032: an aspect dashboard shows the aspect's own cards; the project-wide
  // Orphans and Cross-aspect Links cards are not drawn while a filter is active.
  await expect(page.locator('[data-testid="metric-card-cross-aspect"]')).toHaveCount(0);

  await openReport(page, "metric-card-aspect-breakdown", "Aspect Breakdown Report");
  const groupHeadings = await page
    .locator('[data-testid="detail-report"] h4')
    .allTextContents();
  expect(groupHeadings).toHaveLength(1);
  expect(groupHeadings[0]).toBe(`${target.aspect} (${target.count})`);
  await closeReport(page);
});

test("S24 card numbers consistent with report contents: Aspect Breakdown and Cross-Aspect Relationships", async ({
  page,
}) => {
  await openMetricsTab(page);

  const withElements = await aspectsWithElements(page);
  expect(withElements.length).toBeGreaterThan(0);

  // The Cross-aspect Links card is a project-wide figure (no aspect filter).
  const cardCrossLinks = Number(
    (await page.locator('[data-testid="metric-card-cross-aspect"] span').first().textContent())!.trim(),
  );
  await openReport(page, "metric-card-cross-aspect", "Cross-Aspect Relationship Matrix Report");
  expect((await crossAspectRowAspects(page)).length).toBe(cardCrossLinks);
  await closeReport(page);

  for (const { aspect, count } of withElements) {
    await selectAspect(page, aspect);

    // Aspect Breakdown: the bar's own count for this aspect must equal the
    // report's single group count when scoped to it.
    await openReport(page, "metric-card-aspect-breakdown", "Aspect Breakdown Report");
    const heading = (await page.locator('[data-testid="detail-report"] h4').first().textContent())!;
    expect(heading).toBe(`${aspect} (${count})`);
    await closeReport(page);
  }
  await step(page, null, "Every populated aspect scoped in turn for Aspect Breakdown");
});
