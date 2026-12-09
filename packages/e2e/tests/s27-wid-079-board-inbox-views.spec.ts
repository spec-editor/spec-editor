import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl, step } from "./helpers.js";

/**
 * S27 — WID-079: the former Board and Inbox open as views of the element
 * screen, not as separate pages. Board is the tree's delivery-status filter;
 * Inbox is the "what is waiting for me" run/text view opened by page address.
 * Screenshots are saved as acceptance artifacts.
 *
 * @implements WID-079
 */
test("WID-079 Board: tree status filter @element-view-axes", async ({ page }) => {
  await openElementViewByUrl(page, {
    elementId: "MOD-1",
    time: "design",
    media: "text",
    viewTestId: "element-design-text",
  });
  const filter = page.locator('[data-testid="tree-status-filter"]');
  await expect(filter).toBeVisible();
  await step(page, null, "wid-079-board-all-statuses");
  const options = await filter.locator("option").evaluateAll((els) => els.map((e) => (e as HTMLOptionElement).value));
  const status = options.find((v) => v !== "");
  if (status) {
    await filter.selectOption(status);
    await step(page, null, "wid-079-board-filtered");
  }
});

test("WID-079 Inbox: what-is-waiting view by page address @element-view-axes", async ({ page }) => {
  await openElementViewByUrl(page, {
    elementId: "MOD-1",
    time: "run",
    media: "text",
  });
  // COM-510: run × text of a selected element is that element's own text;
  // the global Inbox opens from the Time-axis «Inbox» tab (CON-103).
  await page.locator('[data-spec-id="CON-103"]').first().click();
  await expect(page.locator('[data-testid="view-inbox"]').first()).toBeVisible();
  await step(page, null, "wid-079-inbox");
  expect(page.url()).not.toMatch(/\/(board|inbox)(\/|$|\?)/);
});
