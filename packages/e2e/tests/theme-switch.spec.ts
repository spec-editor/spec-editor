import { expect, type Page } from "@playwright/test";
import { test } from "./console-guard.js";
import { OSS_ELEMENT_VIEW_AXES, openElementViewByUrl } from "./helpers.js";

/**
 * Themes: links and native form controls keep a 4.5:1 text contrast in the
 * Light and the Dark theme on every screen; Run > Text > Log and
 * Design > Dynamic > Interaction are also filmed in Dark.
 *
 * @implements REQ-185
 * @implements REQ-186
 */
const THEMES = ["light", "dark"] as const;
const SCREENS = OSS_ELEMENT_VIEW_AXES.map((axis) => ({
  name: `${axis.time}-${axis.media}`,
  elementId: "MOD-1",
  time: axis.time,
  media: axis.media,
}));
const RUN_TEXT = { elementId: "MOD-1", time: "run", media: "text", viewTestId: "run-text-log" };

async function shot(page: Page, name: string): Promise<void> {
  const path = test.info().outputPath(`${name}.png`);
  await page.screenshot({ path, fullPage: true });
  await test.info().attach(name, { path, contentType: "image/png" });
}

/** Contrast of every visible `a` / `select` text against its first non-transparent ancestor background. */
async function lowContrast(page: Page, selector: string): Promise<string[]> {
  return page.evaluate((sel) => {
    type RGBA = [number, number, number, number];
    const parse = (c: string): RGBA => {
      const m = c.match(/[\d.]+/g)?.map(Number) ?? [0, 0, 0, 0];
      return [m[0] ?? 0, m[1] ?? 0, m[2] ?? 0, m[3] ?? 1];
    };
    const lum = ([r, g, b]: RGBA) => {
      const f = (v: number) => { const s = v / 255; return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4; };
      return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b);
    };
    const bgOf = (el: Element): RGBA => {
      const layers: RGBA[] = [];
      for (let e: Element | null = el; e; e = e.parentElement) {
        const c = parse(getComputedStyle(e).backgroundColor);
        if (c[3] > 0) layers.push(c);
        if (c[3] >= 1) break;
      }
      let base: RGBA = [255, 255, 255, 1];
      for (const c of layers.reverse()) {
        base = [0, 1, 2].map((i) => c[i] * c[3] + base[i] * (1 - c[3])).concat(1) as RGBA;
      }
      return base;
    };
    const bad: string[] = [];
    for (const el of Array.from(document.querySelectorAll(sel))) {
      const r = el.getBoundingClientRect();
      const cs = getComputedStyle(el);
      if (r.width === 0 || r.height === 0 || cs.visibility === "hidden" || cs.display === "none") continue;
      if (!(el.textContent ?? "").trim() && el.tagName !== "SELECT") continue;
      const fg = parse(cs.color);
      const bg = bgOf(el);
      const [a, b] = [lum(fg), lum(bg)];
      const ratio = (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
      if (ratio < 4.5) bad.push(`${el.tagName.toLowerCase()} "${(el.textContent ?? "").trim().slice(0, 30)}" ${ratio.toFixed(2)}`);
    }
    return bad;
  }, selector);
}

async function openScreen(page: Page, theme: string, s: { elementId?: string; time: string; media: string; viewTestId?: string }): Promise<void> {
  await page.addInitScript((t) => window.localStorage.setItem("theme", t), theme);
  await openElementViewByUrl(page, { elementId: s.elementId, time: s.time, media: s.media, viewTestId: s.viewTestId });
}

for (const theme of THEMES) {
  test(`link text has contrast of at least 4.5:1 on every screen in ${theme} @theme-switch link-contrast`, async ({ page }) => {
    test.setTimeout(240_000);
    for (const s of SCREENS) {
      await openScreen(page, theme, s);
      await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
      expect(await lowContrast(page, "a, [role=link]"), `${s.name} ${theme}`).toEqual([]);
    }
  });

  test(`report select follows the ${theme} theme @theme-switch select-theme`, async ({ page }) => {
    await openScreen(page, theme, RUN_TEXT);
    const select = page.locator('[data-testid="run-text-log-filter-level"]');
    await expect(select).toBeVisible();
    const bg = await select.evaluate((el) => getComputedStyle(el).backgroundColor);
    const [r, g, b] = (bg.match(/[\d.]+/g) ?? ["255", "255", "255"]).map(Number);
    const brightness = (r + g + b) / 3;
    if (theme === "dark") expect(brightness, `select background ${bg}`).toBeLessThan(128);
    else expect(brightness, `select background ${bg}`).toBeGreaterThan(128);
    expect(await lowContrast(page, "select")).toEqual([]);
    await shot(page, `select-${theme}`);
  });
}

test("dark screenshots of Run > Text > Log and Design > Dynamic > Interaction @theme-switch link-contrast dark-screenshots", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await openScreen(page, "dark", RUN_TEXT);
  await shot(page, "dark-run-text-log");
  await openElementViewByUrl(page, { elementId: "DSC-029", time: "design", media: "dynamic", viewTestId: "interaction-view" });
  await shot(page, "dark-design-dynamic-interaction");
});
