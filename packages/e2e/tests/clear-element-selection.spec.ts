import { expect, type Page, type TestInfo } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl } from "./helpers.js";

const ELEMENT = "MOD-1";
const VIEWS: Record<string, { time: string; media: string; view?: string }> = {
  overview: { time: "design", media: "image", view: "overview" },
  "run-events": { time: "run", media: "dynamic", view: "run-events" },
  trace: { time: "design", media: "image", view: "trace" },
  diagram: { time: "design", media: "text" },
  report: { time: "design", media: "text", view: "report" },
  inbox: { time: "run", media: "text" },
};

async function expectUnscoped(page: Page, testInfo: TestInfo, name: string): Promise<void> {
  await expect(page.getByTestId("selected-element-chip")).toHaveCount(0);
  await expect.poll(() => new URL(page.url()).searchParams.has("element")).toBe(false);
  await expect.poll(() => new URL(page.url()).searchParams.has("scope")).toBe(false);
  await testInfo.attach(name, { body: await page.screenshot(), contentType: "image/png" });
}

/**
 * @implements COM-2322
 * COM-2322.clear_element_selection: on every view the selected element is one chip
 * with ×, and activating × drops `element=` from the URL.
 */
test.describe("clear-element-selection", () => {
  for (const [view, axes] of Object.entries(VIEWS)) {
    test(`clear-element-selection: × on the chip on ${view}`, async ({ page }, testInfo) => {
      await openElementViewByUrl(page, { elementId: ELEMENT, ...axes });
      await expect(page.getByTestId("selected-element-chip")).toHaveCount(1);
      await page.getByTestId("selected-element-chip-clear").click();
      await expectUnscoped(page, testInfo, `clear-${view}`);
    });
  }
});

/**
 * @implements COM-2323
 * COM-2323.clear_selection_by_key: Esc clears the selection exactly as × does.
 */
test.describe("clear-selection-by-key", () => {
  for (const [view, axes] of Object.entries(VIEWS)) {
    test(`clear-selection-by-key: Esc on ${view}`, async ({ page }, testInfo) => {
      await openElementViewByUrl(page, { elementId: ELEMENT, ...axes });
      await expect(page.getByTestId("selected-element-chip")).toHaveCount(1);
      await page.locator("body").press("Escape");
      await expectUnscoped(page, testInfo, `esc-${view}`);
    });

    test(`clear-selection-by-key: second tree click on ${view}`, async ({ page }, testInfo) => {
      await openElementViewByUrl(page, { elementId: ELEMENT, ...axes });
      await expect(page.getByTestId("selected-element-chip")).toHaveCount(1);
      await page.locator(`.element-item[data-element-id="${ELEMENT}"]`).first().click();
      await expectUnscoped(page, testInfo, `tree-click-${view}`);
    });
  }
});
