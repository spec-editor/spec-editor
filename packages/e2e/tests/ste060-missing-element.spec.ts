import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl, step } from "./helpers.js";

/** @implements STE-060 */
test("STE-060 missing element address shows one message without section errors or console errors", async ({ page }) => {
  const errors: string[] = [];
  page.on("console", (message) => { if (message.type() === "error") errors.push(message.text()); });
  await openElementViewByUrl(page, { elementId: "MOD-STE060-MISSING", time: "design", media: "text" });
  const message = page.getByText("Element MOD-STE060-MISSING not found.", { exact: true });
  await expect(message).toHaveCount(1);
  await expect(message).toBeVisible();
  await expect(page.locator(".element-card .error-state, .element-card .element-card-section")).toHaveCount(0);
  await expect(page.locator(".element-card").getByRole("button", { name: /retry/i })).toHaveCount(0);
  await step(page, null, "STE-060 missing element shows one message");
  expect(errors).toEqual([]);
});

test("STE-060 Inbox row selection stays local when switching to an element view", async ({ page }) => {
  const cardRequests: string[] = [];
  page.on("request", (request) => {
    if (request.method() !== "POST" || !request.url().endsWith("/mcp")) return;
    const body = request.postDataJSON();
    if (body?.params?.name === "load_card") cardRequests.push(body.params.arguments.element_id);
  });
  await openElementViewByUrl(page, { elementId: "MOD-1", time: "design", media: "text", viewTestId: "element-design-text" });
  await page.getByTestId("axis-inbox-tile").click();
  const row = page.locator(".owner-inbox-screen-row").filter({ hasText: "Should checkout retry once on a timeout?" });
  await expect(row).toBeVisible();
  await row.locator(".owner-inbox-screen-row-title").click();
  await expect(page.getByRole("complementary", { name: "Inbox item details" })).toBeVisible();
  await expect(page).toHaveURL(/element=MOD-1/);
  await page.getByTestId("axis-time-design").click();
  await page.getByTestId("axis-media-text").click();
  await expect(page.getByTestId("element-design-text")).toBeVisible();
  await expect(page.locator('[data-testid="design-header-id"]')).toHaveText("MOD-1");
  expect(cardRequests.every((id) => id === "MOD-1")).toBe(true);
});

for (const id of ["Q-3662", "Q-NONNUMERIC"]) {
  test(`STE-060 rejects ${id} as an element in a page address`, async ({ page }) => {
    await openElementViewByUrl(page, { elementId: id, time: "design", media: "text" });
    await expect(page).not.toHaveURL(new RegExp(`element=${id}`));
    await expect(page.locator(".element-card")).toHaveCount(0);
  });
}
