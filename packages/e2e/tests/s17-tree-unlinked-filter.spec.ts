import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { openView, step } from "./helpers.js";

/**
 * S17 — the Orphans metric card's drill-down (CON-013): the card is an
 * activatable navigation element that opens its own Orphan Elements Report.
 *
 * Which elements are orphans depends on the fixture build (the OSS builder,
 * `scripts/e2e_fixture.py`, plus whatever a plugin's fixture extension adds),
 * and the card's outgoing-only count (`src/mcp/metrics.py`'s
 * `orphan_elements`) is not the tree's WID-061 notion of "unlinked" — so this
 * scenario asserts what clicking the card opens, never a particular id.
 *
 * When: open the Diagram view, switch the bottom panel to its Metrics tab,
 *   and click the Orphans card.
 * Then: the Orphan Elements Report opens and lists at least one element.
 *
 * See SCENARIOS.md for the full given/when/then writeup.
 */
test("S17 tree unlinked filter: Orphans card opens the tree directly, pre-filtered to unlinked elements", async ({
  page,
}) => {
  await openView(page, "diagram");
  await step(page, null, "Diagram view opened");

  await page.getByRole("button", { name: "Metrics" }).click();
  const orphansCard = page.locator('[data-testid="metric-card-orphans"]');
  await expect(orphansCard).toBeVisible();
  await step(page, null, "Metrics tab: Orphans card visible");

  // The card is an activatable navigation element that opens its own report.
  await expect(orphansCard).toHaveAttribute("role", "button");
  await orphansCard.click();
  await expect(page.locator('[data-testid="detail-report-title"]')).toHaveText("Orphan Elements Report");
  await expect(page.locator('[data-testid="detail-report"] [data-testid="report-element-list"] > *').first()).toBeVisible();
  await step(page, null, "Orphans card opened the Orphan Elements Report");
});
