import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl, step } from "./helpers.js";

/**
 * S41 — WID-079: design × text of DSC-032. The right column is the lineage
 * panel (parent + sibling rows with id, title, status); the card shows no
 * `own:` / `attributes:` lines and keeps unknown fields in a collapsed «Raw»
 * disclosure. Board and Inbox open by page address; screenshots are saved.
 * Parents are shown inline by id and status is a colour marker (CON-097).
 *
 * @implements WID-079
 * @implements CON-097
 * @implements CON-131
 * @implements CON-054
 * @implements CON-055
 */
const open = (page: import("@playwright/test").Page) =>
  openElementViewByUrl(page, {
    elementId: "DSC-032",
    time: "design",
    media: "text",
    viewTestId: "element-design-text",
  });

test("S41 lineage panel lists parent and siblings @element-lineage-panel @element-view-axes", async ({ page }) => {
  await open(page);
  const panel = page.locator('[data-testid="lineage-panel"]');
  await expect(panel).toBeVisible();
  const parent = panel.locator('[data-testid="lineage-parents"] [data-testid="lineage-row"]');
  await expect(parent).toHaveCount(1);
  await expect(parent).toHaveAttribute("data-element-id", "HLS-006");
  await expect(parent).toHaveText("HLS-006");
  const siblings = panel.locator('[data-testid="lineage-siblings"] [data-testid="lineage-row"]');
  const ids = await siblings.evaluateAll((els) => els.map((e) => e.getAttribute("data-element-id")));
  for (let n = 29; n <= 37; n++) {
    const id = `DSC-${String(n).padStart(3, "0")}`;
    if (id === "DSC-032") continue;
    expect(ids).toContain(id);
    const row = siblings.filter({ has: page.locator(`xpath=self::*[@data-element-id="${id}"]`) });
    await expect(row).toContainText("Dialogue step");
    await expect(row.locator('.lineage-status[data-status="confirmed"]')).toHaveCount(1);
    await expect(row).not.toContainText("confirmed");
  }
});

test("S41 lineage panel orders parents before siblings and has no empty children slot @element-lineage-panel @element-view-axes", async ({ page }) => {
  await open(page);
  const panel = page.locator('[data-testid="lineage-panel"]');
  await expect(panel).toBeVisible();
  // The panel renders its loading state before its lineage request finishes.
  const groups = panel.locator('[data-testid^="lineage-"]:is(p, section)');
  await expect(groups).toHaveCount(2);
  // DSC-032 has no children: no placeholder section is rendered for that slot.
  await expect(panel.locator('[data-testid="lineage-children"]')).toHaveCount(0);
  const sections = await groups.evaluateAll((els) => els.map((e) => e.getAttribute("data-testid")));
  expect(sections).toEqual(["lineage-parents", "lineage-siblings"]);
  // The selected element itself is not listed as its own sibling.
  await expect(panel.locator('[data-testid="lineage-row"][data-element-id="DSC-032"]')).toHaveCount(0);
});

test("S41 right column has no own:/attributes: lines; raw is collapsed @element-card-no-raw-dump @element-view-axes", async ({ page }) => {
  await open(page);
  const lines = (await page.locator('[data-testid="lineage-panel"]').innerText()).split("\n");
  for (const line of lines) expect(line.trimStart()).not.toMatch(/^(own|attributes):/);
  for (const raw of await page.locator('[data-testid="view-card-raw"]').all()) {
    expect(await raw.evaluate((el) => (el as HTMLDetailsElement).open)).toBe(false);
  }
  await expect(page.locator('[data-testid="lineage-panel"] pre')).toHaveCount(0);
});

test("S41 Board and Inbox open by page address @element-view-axes", async ({ page }) => {
  await openElementViewByUrl(page, { elementId: "DSC-032", time: "design", media: "dynamic" });
  await page.getByRole("tab", { name: "Delivery" }).click();
  await expect(page.locator('[data-testid="delivery-board"]').first()).toBeVisible();
  await step(page, null, "s41-board");
  await openElementViewByUrl(page, { elementId: "DSC-032", time: "run", media: "text" });
  await page.locator('[data-spec-id="CON-103"]').first().click();
  await expect(page.locator('[data-testid="view-inbox"]').first()).toBeVisible();
  await step(page, null, "s41-inbox");
});

test("S41 DSC-032 card screenshot for the vision check @element-lineage-panel @element-view-axes", async ({ page }) => {
  await open(page);
  await step(page, null, "s41-dsc-032-card");
});
