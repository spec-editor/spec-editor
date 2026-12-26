import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl } from "./helpers.js";

// @implements WID-168
// @implements WID-168.render_module_library_catalog
/**
 * WID-168 — Module library catalog with semantic search in Design × Text.
 * User opens Design × Text, opens the Catalog view, types a natural-language
 * semantic search query, and sees matching modules with methodology and
 * modification number, author, price, rating, and fit with the open project.
 */
test("Design × Text module library catalog ranks modules by semantic search and matches reference screenshot", async ({
  page,
}) => {
  const consoleErrors: string[] = [];
  page.on("console", (msg) => {
    if (msg.type() === "error") {
      consoleErrors.push(msg.text());
    }
  });
  page.on("pageerror", (err) => {
    consoleErrors.push(err.message);
  });
  await page.route("**/api/funnel/ui-view", (route) => route.fulfill({ status: 204 }));
  await page.setViewportSize({ width: 1440, height: 1200 });

  await openElementViewByUrl(page, {
    time: "design",
    media: "text",
    viewTestId: "view-diagram",
  });

  const catalogTab = page.getByTestId("axis-view-catalog");
  await expect(catalogTab).toBeVisible();
  await expect(catalogTab).toHaveText("Catalog");
  await catalogTab.click();
  await expect(catalogTab).toHaveAttribute("aria-selected", "true");

  const catalog = page.locator('[data-spec-id="WID-168"]');
  await expect(catalog).toBeVisible();
  await expect(catalog).toHaveAttribute("data-loading", "false");
  await expect(catalog).toHaveAttribute("data-loaded-query", "");
  await expect(catalog.getByTestId("module-catalog-count")).toHaveText("7 of 7 modules");
  await expect(catalog.getByTestId("module-catalog-project-context")).toHaveText(
    "Open project: software · mod 1",
  );

  const query = "capture annotated UI defect reports from reviewers";
  const searchInput = catalog.getByTestId("module-catalog-search-input");
  await searchInput.fill(query);
  await searchInput.evaluate((el) => (el as HTMLElement).blur());

  await expect(catalog).toHaveAttribute("data-loaded-query", query, { timeout: 15_000 });
  await expect(catalog).toHaveAttribute("data-loading", "false");
  await expect(catalog.getByTestId("module-catalog-search-mode")).toHaveText("Semantic match");
  await expect(catalog.getByTestId("module-catalog-count")).toHaveText("4 of 7 modules");

  const cards = catalog.getByTestId("module-catalog-card");
  await expect(cards).toHaveCount(4);

  const feedbackCard = cards.nth(0);
  await expect(feedbackCard).toHaveAttribute("data-module-id", "owner-feedback-widget");
  await expect(feedbackCard.getByTestId("module-card-title")).toHaveText(
    "Owner Feedback Drawer Widget",
  );
  await expect(feedbackCard.getByTestId("module-card-methodology")).toHaveText("software · mod 1");
  await expect(feedbackCard.getByTestId("module-card-author")).toHaveText("spec-editor");
  await expect(feedbackCard.getByTestId("module-card-price")).toHaveText("$15.00");
  await expect(feedbackCard.getByTestId("module-card-rating")).toHaveText("★ 4.9 / 5");
  await expect(feedbackCard.getByTestId("module-card-fit")).toHaveText("Compatible (99%)");

  const auditCard = cards.nth(1);
  await expect(auditCard).toHaveAttribute("data-module-id", "audit-trail-ledger");
  await expect(auditCard.getByTestId("module-card-methodology")).toHaveText("software · mod 2");
  await expect(auditCard.getByTestId("module-card-author")).toHaveText("governance-team");
  await expect(auditCard.getByTestId("module-card-price")).toHaveText("$20.00");
  await expect(auditCard.getByTestId("module-card-rating")).toHaveText("★ 4.5 / 5");
  await expect(auditCard.getByTestId("module-card-fit")).toHaveText("Partial fit (60%)");

  await expect(
    page.locator('[role="alert"]:not(#__next-route-announcer__), .toast-error, [data-testid="error-toast"]'),
  ).toHaveCount(0);
  expect(consoleErrors).toEqual([]);

  await page.mouse.move(0, 0);
  await expect(catalog).toHaveScreenshot("module-library-catalog-search.png");
});
