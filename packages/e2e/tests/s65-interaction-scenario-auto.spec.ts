import { expect, type Page } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl, selectFromElementTree } from "./helpers.js";

/**
 * S65 — the Interaction tab chooses its scenario on open (tree selection or
 * address, last used, first) and shows an empty state for a scenario without
 * ordered steps.
 *
 * @implements CON-030
 * @implements DSC-029
 * @implements DSC-032
 */
const select = (page: Page) => page.locator('[data-testid="interaction-scenario"]');
const diagram = (page: Page) => page.locator('[data-testid="interaction-diagram"]');
const open = async (page: Page, elementId: string) => {
  await openElementViewByUrl(page, { elementId, time: "design", media: "dynamic", window: "7d" });
  await page.locator('[data-testid="interaction-view"]').waitFor({ state: "visible", timeout: 15_000 });
};
const messages = async (page: Page) =>
  // SVG <text> has no innerText; textContent is defined for it.
  (await diagram(page).locator("svg .messageText").allTextContents()).map((t) => t.trim()).filter(Boolean);

test("S65 ?element=DSC-029 selects it and draws at least 2 lanes and 1 message @interaction-scenario-auto", async ({ page }) => {
  await open(page, "DSC-029");
  await expect(select(page)).toHaveValue(/\bDSC-029$/u, { timeout: 15_000 });
  await expect(diagram(page).locator("svg")).toBeVisible({ timeout: 15_000 });
  expect(await diagram(page).locator("svg rect.actor-top").count()).toBeGreaterThanOrEqual(2);
  expect((await messages(page)).length).toBeGreaterThanOrEqual(1);
});

test("S65 reopening without ?element= shows DSC-029 from localStorage @interaction-scenario-auto", async ({ page }) => {
  await open(page, "DSC-029");
  await expect(select(page)).toHaveValue(/\bDSC-029$/u, { timeout: 15_000 });
  await open(page, "MOD-1");
  await expect(select(page)).toHaveValue(/\bDSC-029$/u, { timeout: 15_000 });
});

test("S65 with nothing stored a drawable scenario is selected @interaction-scenario-auto", async ({ page }) => {
  await open(page, "MOD-1");
  await expect(select(page)).not.toHaveValue("", { timeout: 15_000 });
  await expect(select(page)).toHaveValue(/\bDSC-029$/u);
  await expect(diagram(page).locator("svg")).toBeVisible();
});

test("S65 selecting another scenario in the tree changes the select and the messages @interaction-scenario-auto", async ({ page }) => {
  await open(page, "DSC-029");
  await expect(select(page)).toHaveValue(/\bDSC-029$/u, { timeout: 15_000 });
  await expect(diagram(page).locator("svg")).toBeVisible({ timeout: 15_000 });
  const before = await messages(page);
  await selectFromElementTree(page, "SCN-1");
  await expect(select(page)).toHaveValue(/\bSCN-1$/u,{ timeout: 15_000 });
  await expect.poll(() => messages(page), { timeout: 15_000 }).not.toEqual(before);
});

test("S65 ?element=DSC-032 shows the empty state and no svg @interaction-scenario-auto", async ({ page }) => {
  await open(page, "DSC-032");
  await expect(page.locator('[data-testid="interaction-view"]')).toContainText("DSC-032 has no ordered steps", { timeout: 15_000 });
  await expect(page.locator('[data-testid="interaction-view"] svg')).toHaveCount(0);
  await expect(page.locator('[data-testid="interaction-no-steps-link"]')).toHaveText("DSC-032");
  await expect(page.getByTestId("interaction-no-steps-hint")).toHaveText("Add next_step links to it or pick another scenario.");
});
