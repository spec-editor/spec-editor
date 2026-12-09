import { expect, type Page } from "@playwright/test";
import { test } from "./console-guard.js";
import { OSS_ELEMENT_VIEW_AXES, openElementViewByUrl, step } from "./helpers.js";

/**
 * S59 — text on tiles keeps a contrast of at least 4.5:1 in the Light and the
 * Dark theme. For each theme the six time × media screens, the element card,
 * the Delivery lanes and the axis matrix are opened, a screenshot is saved and
 * the computed contrast of every text node on a tile is measured. Run with
 * `--grep "@theme-switch contrast"`.
 *
 * @implements REQ-130
 * @implements WID-107
 */
const THEMES = ["light", "dark"] as const;
const MIN_RATIO = 4.5;
const TILE_SELECTOR =
  '[role="tab"], [class*="tile"], [class*="lane"], [class*="card"], [data-spec-id="WID-012"] *';

test.use({ viewport: { width: 1440, height: 900 } });

/** Returns the tile text nodes whose contrast against the effective background is below `min`. */
async function lowContrast(page: Page, min: number): Promise<string[]> {
  return page.evaluate(
    ({ selector, min }) => {
      type Rgba = [number, number, number, number];
      const parse = (c: string): Rgba => {
        const m = c.match(/rgba?\(([^)]+)\)/);
        if (!m) return [0, 0, 0, 0];
        const p = m[1].split(/[ ,/]+/).filter(Boolean).map(Number);
        return [p[0], p[1], p[2], p.length > 3 ? p[3] : 1];
      };
      const lum = ([r, g, b]: Rgba) => {
        const f = (v: number) => {
          const s = v / 255;
          return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
        };
        return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b);
      };
      const over = (top: Rgba, base: Rgba): Rgba => {
        const a = top[3];
        return [0, 1, 2].map((i) => top[i] * a + base[i] * (1 - a)).concat(1) as Rgba;
      };
      const background = (el: Element): Rgba => {
        const layers: Rgba[] = [];
        for (let n: Element | null = el; n; n = n.parentElement) {
          const c = parse(getComputedStyle(n).backgroundColor);
          if (c[3] > 0) layers.push(c);
          if (c[3] === 1) break;
        }
        return layers.reduceRight((base, l) => over(l, base), [255, 255, 255, 1] as Rgba);
      };
      const bad: string[] = [];
      const seen = new Set<Element>();
      for (const tile of document.querySelectorAll(selector)) {
        for (const node of tile.childNodes) {
          const el = node.parentElement;
          if (node.nodeType !== 3 || !node.textContent?.trim() || !el || seen.has(el)) continue;
          seen.add(el);
          const st = getComputedStyle(el);
          if (st.visibility === "hidden" || st.display === "none" || el.getClientRects().length === 0) continue;
          const bg = background(el);
          const fg = over(parse(st.color), bg);
          const [hi, lo] = [lum(fg), lum(bg)].sort((a, b) => b - a);
          const ratio = (hi + 0.05) / (lo + 0.05);
          if (ratio < min) bad.push(`${el.tagName.toLowerCase()}.${el.className} "${node.textContent.trim().slice(0, 30)}" ${ratio.toFixed(2)}`);
        }
      }
      return bad;
    },
    { selector: TILE_SELECTOR, min },
  );
}

for (const theme of THEMES) {
  test.describe(`${theme} @theme-switch contrast`, () => {
    test.beforeEach(async ({ page }) => {
      await page.addInitScript((t) => localStorage.setItem("theme", t), theme);
    });

    for (const axis of OSS_ELEMENT_VIEW_AXES) {
      test(`${theme} ${axis.time} x ${axis.media} @theme-switch contrast`, async ({ page }) => {
        await openElementViewByUrl(page, { elementId: "MOD-1", time: axis.time, media: axis.media, viewTestId: axis.viewTestId });
        await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
        await step(page, null, `theme-${theme}-${axis.time}-${axis.media}`);
        expect(await lowContrast(page, MIN_RATIO)).toEqual([]);
      });
    }

    test(`${theme} delivery lanes @theme-switch contrast`, async ({ page }) => {
      await openElementViewByUrl(page, { time: "design", media: "dynamic", window: "24h" });
      await page.getByRole("tab", { name: "Delivery" }).or(page.getByRole("button", { name: "Delivery" })).first().click();
      await expect(page.locator('[data-spec-id="WID-084"][data-testid="view-delivery"]')).toBeVisible({ timeout: 15_000 });
      await step(page, null, `theme-${theme}-delivery-lanes`);
      expect(await lowContrast(page, MIN_RATIO)).toEqual([]);
    });

    test(`${theme} element card and axis matrix @theme-switch contrast`, async ({ page }) => {
      await openElementViewByUrl(page, { elementId: "MOD-1", time: "design", media: "text", viewTestId: "element-design-text" });
      await expect(page.locator('[data-spec-id="WID-012"]')).toBeVisible();
      await step(page, null, `theme-${theme}-element-card-axis-matrix`);
      expect(await lowContrast(page, MIN_RATIO)).toEqual([]);
    });
  });
}
