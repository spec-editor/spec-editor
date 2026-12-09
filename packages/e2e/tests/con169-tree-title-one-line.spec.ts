import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { openView, step } from "./helpers.js";

/**
 * CON-169 — every element title in the left-column tree stays on one line at
 * 1280 and 1920 px; a long one ends in a CSS ellipsis and shows its full text
 * in the TruncatedLabel tooltip (CON-004). Row height does not change.
 *
 * @implements CON-169
 */
const WIDTHS = [1280, 1920];
const SCREENS = ["inbox", "diagram"] as const;

for (const view of SCREENS) {
  for (const width of WIDTHS) {
    test(`Tree titles stay on one line: ${view} at ${width}px @tree-title-one-line`, async ({ page }) => {
      await page.setViewportSize({ width, height: 900 });
      await openView(page, view);
      const titles = page.locator(".element-item .element-title");
      await expect(titles.first()).toBeVisible({ timeout: 15_000 });

      const metrics = await titles.evaluateAll((els) =>
        els.map((el) => {
          const cs = getComputedStyle(el);
          const row = el.closest(".element-item") as HTMLElement;
          const lineHeight = parseFloat(cs.lineHeight) || parseFloat(cs.fontSize) * 1.2;
          return {
            text: el.textContent ?? "",
            whiteSpace: cs.whiteSpace,
            textOverflow: cs.textOverflow,
            overflow: cs.overflow,
            lines: Math.round(el.getBoundingClientRect().height / lineHeight) || 1,
            rowHeight: row.getBoundingClientRect().height,
            clipped: el.scrollWidth > el.clientWidth + 1,
          };
        }),
      );
      expect(metrics.length).toBeGreaterThan(0);
      const rowHeights = new Set(metrics.map((m) => Math.round(m.rowHeight)));
      for (const m of metrics) {
        expect(m.whiteSpace, m.text).toBe("nowrap");
        expect(m.textOverflow, m.text).toBe("ellipsis");
        expect(m.overflow, m.text).toBe("hidden");
        expect(m.lines, `${m.text} wraps`).toBe(1);
      }
      expect(rowHeights.size, `row heights differ: ${[...rowHeights]}`).toBe(1);

      const clippedIdx = metrics.findIndex((m) => m.clipped);
      if (clippedIdx >= 0) {
        const title = titles.nth(clippedIdx);
        await title.scrollIntoViewIfNeeded();
        await title.hover();
        const tip = page.locator('[role="tooltip"]');
        await expect(tip).toBeVisible({ timeout: 5_000 });
        await expect(tip).toHaveText(metrics[clippedIdx].text);
      }
      await step(page, null, `Tree titles ${view} ${width}`);
    });
  }
}
