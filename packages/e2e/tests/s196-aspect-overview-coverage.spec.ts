import AxeBuilder from "@axe-core/playwright";
import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { openView } from "./helpers.js";

/**
 * S196 — aspect overview at 1440x900: legible labels, no page scrollbar,
 * contrast, and coverage figures from @implements markers and passed
 * acceptance; an aspect without data reads "no data" and is not coloured hole.
 * The trace map renders the same AspectOverview component, so it shows the
 * same figures and the same rule.
 *
 * @implements WID-086
 */
const ROOT = '[data-spec-id="WID-081"]';
const ROW = '[data-testid="aspect-health-row"]';
const FIGURE = /^(code|tests) (?:no data|(\d+)% \((\d+) of (\d+)\))$/;

test.describe("aspect overview coverage @aspect-overview-coverage", () => {
  test.use({ viewport: { width: 1440, height: 900 } });

  test.beforeEach(async ({ page }) => {
    await openView(page, "overview");
    await expect(page.locator(ROOT).locator('[data-testid="aspect-overview-node"]').first()).toBeVisible();
    await expect(page.locator(ROW).first()).toBeVisible();
  });

  test("WID-086 labels have no underscores, no page scrollbar, axe contrast", async ({ page }) => {
    for (const label of await page.locator(ROOT).locator('[data-testid="aspect-overview-node"] text').allTextContents()) {
      expect(label).not.toContain("_");
    }
    const overflow = await page.evaluate(() => document.documentElement.scrollHeight - document.documentElement.clientHeight);
    expect(overflow).toBeLessThanOrEqual(0);
    const results = await new AxeBuilder({ page }).include(ROOT).withRules(["color-contrast"]).analyze();
    expect(results.violations.filter((v) => v.id === "color-contrast")).toEqual([]);
  });

  test("WID-086 figures are real counts or 'no data', and no data is never hole", async ({ page }) => {
    const rows = await page.locator(ROW).evaluateAll((els) =>
      els.map((el) => ({
        aspect: el.getAttribute("data-aspect") ?? "",
        code: el.querySelector('[data-testid="aspect-health-code"]')?.textContent?.trim() ?? "",
        tests: el.querySelector('[data-testid="aspect-health-tests"]')?.textContent?.trim() ?? "",
      })),
    );
    expect(rows.length).toBeGreaterThan(0);
    for (const r of rows) {
      for (const text of [r.code, r.tests]) {
        const m = text.match(FIGURE);
        expect(m, `${r.aspect}: "${text}"`).not.toBeNull();
        if (m && m[2] !== undefined) {
          // A real figure comes with a count: a marker/passed AC means non-zero.
          expect(Number(m[3])).toBeGreaterThan(0);
          expect(Number(m[4])).toBeGreaterThanOrEqual(Number(m[3]));
        }
      }
    }
    const noData = await page
      .locator(ROOT)
      .locator('[data-testid="aspect-overview-node"].health-nodata')
      .evaluateAll((els) => els.map((el) => el.querySelector("text")?.textContent ?? ""));
    for (const text of noData) expect(text).toContain("no data");
    // A node coloured hole is a node that has data.
    const holes = page.locator(ROOT).locator('[data-testid="aspect-overview-node"].health-hole');
    for (const text of await holes.evaluateAll((els) => els.map((el) => el.querySelector("text")?.textContent ?? ""))) {
      expect(text).not.toContain("no data");
    }
  });

  test("WID-086 the trace map agrees with the overview", async ({ page }) => {
    const figures = async () => page.locator(ROW).evaluateAll((els) => els.map((el) => el.textContent ?? ""));
    const overview = await figures();
    await openView(page, "trace");
    // REQ-206: Atlas may replace the trace map; compare only when it is the aspect overview.
    if (!(await page.locator(ROOT).count())) test.skip(true, "trace view is not the aspect overview");
    await expect(page.locator(ROW).first()).toBeVisible();
    expect(await figures()).toEqual(overview);
  });
});
