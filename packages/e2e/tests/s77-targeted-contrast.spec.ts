import AxeBuilder from "@axe-core/playwright";
import { expect, type Page } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl, step } from "./helpers.js";

const themes = ["light", "dark"] as const;

async function renderedContrast(page: Page, selector: string) {
  return page.locator(selector).evaluateAll((els) => {
    const rgb = (v: string): [number, number, number, number] => {
      const m = v.match(/rgba?\(([^)]+)\)/);
      const p = m?.[1].split(/[ ,/]+/).filter(Boolean).map(Number) ?? [0, 0, 0, 0];
      return [p[0], p[1], p[2], p.length > 3 ? p[3] : 1];
    };
    const over = (top: ReturnType<typeof rgb>, bottom: ReturnType<typeof rgb>) => {
      const a = top[3];
      return [0, 1, 2].map((i) => top[i] * a + bottom[i] * (1 - a)) as [number, number, number];
    };
    return els.filter((el) => el.getClientRects().length).map((el) => {
      const style = getComputedStyle(el);
      let effectiveOpacity = 1;
      for (let n: Element | null = el; n; n = n.parentElement) effectiveOpacity *= Number(getComputedStyle(n).opacity);
      let bg: ReturnType<typeof rgb> = [255, 255, 255, 1];
      const layers: ReturnType<typeof rgb>[] = [];
      for (let n: Element | null = el; n; n = n.parentElement) {
        const c = rgb(getComputedStyle(n).backgroundColor);
        if (c[3] > 0) layers.push(c);
        if (c[3] === 1) break;
      }
      for (const layer of layers.reverse()) bg = [...over(layer, bg), 1];
      const fg = over(rgb(style.color), bg);
      // Include element opacity as compositing against its effective background.
      const opacity = effectiveOpacity;
      const composedFg = fg.map((v, i) => v * opacity + bg[i] * (1 - opacity)) as [number, number, number];
      const luminance = (c: [number, number, number]) => c.map((v) => {
        const s = v / 255;
        return s <= 0.04045 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
      }).reduce((a, v, i) => a + v * [0.2126, 0.7152, 0.0722][i], 0);
      const [hi, lo] = [luminance(composedFg), luminance([bg[0], bg[1], bg[2]])].sort((a, b) => b - a);
      return { text: el.textContent?.trim(), ratio: (hi + 0.05) / (lo + 0.05), opacity: effectiveOpacity };
    });
  });
}

for (const theme of themes) {
  test(`SRC-BUG-542 Agents lane rendered contrast ${theme} @targeted-contrast`, async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.addInitScript((t) => localStorage.setItem("theme", t), theme);
    await openElementViewByUrl(page, { time: "design", media: "dynamic", window: "8w" });
    await page.getByRole("tab", { name: "Agents" }).or(page.getByRole("button", { name: "Agents" })).first().click();
    await step(page, null, `bug-542-agents-${theme}`);
    const laneNames = page.locator(".timeline-lane-name");
    await expect(laneNames.first()).toBeVisible();
    const labels = await renderedContrast(page, ".timeline-lane-name");
    expect(labels.length).toBeGreaterThan(0);
    for (const label of labels) {
      expect(label.opacity, `${label.text} effective opacity`).toBe(1);
      expect(label.ratio, `${label.text} rendered contrast`).toBeGreaterThanOrEqual(4.5);
    }
    const laneAxe = await new AxeBuilder({ page }).include(".timeline-lane-name").withRules(["color-contrast"]).analyze();
    expect(laneAxe.violations.filter((v) => v.id === "color-contrast")).toEqual([]);
    await laneNames.first().screenshot({ path: test.info().outputPath(`agents-lane-${theme}.png`) });
    // Follows WID-088 / CON-038 (@no-observability-view): the model has no Observability view,
    // so the former blind-chip contrast checks no longer apply; the Agents lane checks above remain.
  });
}
