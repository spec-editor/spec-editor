import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl } from "./helpers.js";

/**
 * S91 — Delivery tab card columns: the card always shows the element title;
 * the where-now text is not printed on the card and appears in a popup while
 * the pointer is over it.
 *
 * @implements CON-088
 */
test.describe("@delivery-card-title-popup", () => {
  test("card shows the title; where-now text only in a hover popup", async ({ page }) => {
    await openElementViewByUrl(page, { time: "design", media: "dynamic", window: "24h" });
    await page.getByRole("tab", { name: "Delivery" }).or(page.getByRole("button", { name: "Delivery" })).first().click();
    const columns = page.getByTestId("delivery-columns");
    await expect(columns).toBeVisible({ timeout: 15_000 });
    const card = columns.getByTestId("delivery-row").first();
    await expect(card).toBeVisible({ timeout: 15_000 });

    await page.mouse.move(0, 0);
    await expect(card.locator(".card-title")).toBeVisible();
    await expect(card.getByTestId("delivery-where-now")).toHaveCount(0);

    await card.hover();
    await expect(card.getByTestId("delivery-where-now")).toBeVisible();

    await page.mouse.move(0, 0);
    await expect(card.getByTestId("delivery-where-now")).toHaveCount(0);
  });
});
