import { expect, type Page } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl, step } from "./helpers.js";

/**
 * S80 — the way back from the element-narrowed delivery board: a card click
 * narrows the board; breadcrumb, «✕ All cards», Esc and browser Back/Forward
 * return to every card with the last selected card highlighted.
 *
 * @implements WID-084
 * @implements CON-129
 */
test.describe("@delivery-way-back", () => {
  let cardId = "";

  test.beforeEach(async ({ page }) => {
    await openElementViewByUrl(page, { time: "design", media: "dynamic" });
    await page.getByRole("tab", { name: "Delivery" }).or(page.getByRole("button", { name: "Delivery" })).first().click();
    const first = page.getByTestId("delivery-row").first();
    await expect(first).toBeVisible({ timeout: 15_000 });
    cardId = ((await first.locator("strong").first().innerText()).split(/\s/)[0] ?? "").trim();
    await first.hover();
    await first.getByTestId("delivery-where-now").click();
    const crumb = page.getByTestId("delivery-breadcrumb");
    await expect(crumb).toBeVisible();
    await expect(crumb.getByTestId("delivery-breadcrumb-root")).toHaveText("Delivery");
    await expect(crumb.locator('[aria-current="page"]')).toHaveText(cardId);
  });

  const expectFullBoard = async (page: Page) => {
    await expect(page.getByTestId("delivery-breadcrumb")).toHaveCount(0);
    await expect(page.getByTestId("delivery-row").first()).toBeVisible();
    const selected = page.locator('[data-testid="delivery-row"][aria-current="true"]');
    await expect(selected).toHaveCount(1);
    await expect(selected.locator("strong").first()).toContainText(cardId);
  };

  test("✕ All cards returns to every card with the selection highlighted", async ({ page }) => {
    await step(page, null, "delivery-narrowed", { description: `board narrowed to ${cardId}` });
    await page.getByTestId("delivery-all-cards").click();
    await expectFullBoard(page);
    await step(page, null, "delivery-full", { description: `full board, ${cardId} highlighted` });
  });

  test("breadcrumb root returns to the full board", async ({ page }) => {
    await page.getByTestId("delivery-breadcrumb-root").click();
    await expectFullBoard(page);
  });

  test("Esc returns to the full board", async ({ page }) => {
    await page.keyboard.press("Escape");
    await expectFullBoard(page);
  });

  test("Back and Forward move between full and narrowed board", async ({ page }) => {
    await page.goBack();
    await expectFullBoard(page);
    await page.goForward();
    await expect(page.getByTestId("delivery-breadcrumb")).toBeVisible();
    await page.getByTestId("delivery-all-cards").click();
    await expectFullBoard(page);
    await page.goBack();
    await expect(page.getByTestId("delivery-breadcrumb")).toBeVisible();
    await page.goForward();
    await expectFullBoard(page);
  });
});
