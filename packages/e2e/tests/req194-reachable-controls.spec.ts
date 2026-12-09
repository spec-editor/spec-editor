import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { readPorts } from "./helpers.js";

const VIEWS = ["inbox", "delivery", "timeline", "workspace", "report", "diagram", "editor", "lifecycle", "atlas", "trace"];
const INTERACTIVE = 'button, a[href], input:not([type="hidden"]), select, textarea, [role="tab"], [role="button"], [role="menuitem"]';

/** @implements REQ-194 -- the element at the centre of every visible interactive element is that element or its descendant. */
async function coveredControls(page: import("@playwright/test").Page): Promise<string[]> {
  return page.evaluate((selector) => {
    const covered: string[] = [];
    for (const node of Array.from(document.querySelectorAll<HTMLElement>(selector))) {
      const style = getComputedStyle(node);
      const box = node.getBoundingClientRect();
      if (!box.width || !box.height || style.visibility === "hidden" || style.display === "none" || style.pointerEvents === "none") continue;
      if ((node as HTMLInputElement).disabled) continue;
      const x = box.x + box.width / 2;
      const y = box.y + box.height / 2;
      // Controls scrolled out of the window are reachable by scrolling, not covered.
      if (x < 0 || y < 0 || x > innerWidth || y > innerHeight) continue;
      const hit = document.elementFromPoint(x, y);
      if (hit && (node.contains(hit) || hit.contains(node) && hit.tagName === "LABEL")) continue;
      const name = node.getAttribute("data-testid") || node.getAttribute("aria-label") || node.textContent?.trim().slice(0, 40) || node.tagName;
      covered.push(`${node.tagName.toLowerCase()}[${name}]`);
    }
    return covered;
  }, INTERACTIVE);
}

for (const theme of ["light", "dark"] as const) {
  for (const width of [1100, 1440]) {
    test(`no covered or clipped control at ${width} ${theme} @reachable-controls`, async ({ page }) => {
      test.setTimeout(120_000);
      await page.setViewportSize({ width, height: 720 });
      await page.addInitScript((theme) => localStorage.setItem("theme", theme), theme);
      const { baseUrl } = readPorts();
      for (const view of VIEWS) {
        await page.goto(`${baseUrl}?view=${view}&time=design&media=text`);
        await page.waitForFunction(() => (window as unknown as { __specEditor?: { plugins?: { status?: string } } }).__specEditor?.plugins?.status === "ready");
        await page.waitForTimeout(500);
        expect(await coveredControls(page), `controls covered on view=${view}`).toEqual([]);
      }
    });
  }
}
