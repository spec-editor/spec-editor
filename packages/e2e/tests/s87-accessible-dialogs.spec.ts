import { expect, type Locator, type Page } from "@playwright/test";
import { test } from "./console-guard.js";
import AxeBuilder from "@axe-core/playwright";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { openView } from "./helpers.js";

// The Report bug button is a header action the cycle plugin registers, so this
// test needs the plugin fixture and is skipped on an OSS-only (core) tree.
const CYCLE_PLUGIN = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "..", "..", "plugins", "cycle");
test.skip(!fs.existsSync(CYCLE_PLUGIN), "report-bug-button comes from the cycle plugin, absent on an OSS-only tree");

async function expectNamedControls(dialog: Locator) {
  const controls = dialog.locator("input, select, textarea");
  const count = await controls.count();
  expect(count).toBeGreaterThan(0);
  for (let i = 0; i < count; i++) {
    await expect(controls.nth(i)).toHaveAccessibleName(/.+/);
  }
}

async function expectFocusWrap(page: Page, dialog: Locator) {
  const items = dialog.locator('a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])');
  const first = items.first();
  const last = items.last();
  await last.focus();
  await page.keyboard.press("Tab");
  await expect(first).toBeFocused();
  await page.keyboard.press("Shift+Tab");
  await expect(last).toBeFocused();
}

test("New element and Report bug dialogs have accessible names and contained keyboard behavior @accessible-dialogs", async ({ page }) => {
  await openView(page, "diagram");

  const newTrigger = page.getByRole("button", { name: "＋ New element", exact: true });
  await newTrigger.click();
  const createDialog = page.getByRole("dialog", { name: "New element", exact: true });
  await expect(createDialog).toBeVisible();
  await expect(createDialog.locator(":focus")).toHaveCount(1);
  await expectNamedControls(createDialog);
  const createAxe = await new AxeBuilder({ page }).include('[role="dialog"][aria-modal="true"]').analyze();
  expect(createAxe.violations, JSON.stringify(createAxe.violations)).toEqual([]);
  await expectFocusWrap(page, createDialog);
  await expect(newTrigger).toBeDisabled();
  await page.keyboard.press("Escape");
  await expect(createDialog).toHaveCount(0);
  await expect(newTrigger).toBeFocused();

  const reportTrigger = page.getByTestId("report-bug-button");
  await reportTrigger.click();
  const reportDialog = page.getByRole("dialog", { name: "Report bug", exact: true });
  await expect(reportDialog).toBeVisible();
  await expect(reportDialog.locator(":focus")).toHaveCount(1);
  await expectNamedControls(reportDialog);
  const axe = await new AxeBuilder({ page }).include('[role="dialog"][aria-modal="true"]').analyze();
  expect(axe.violations, JSON.stringify(axe.violations)).toEqual([]);
  await expectFocusWrap(page, reportDialog);
  await expect(reportTrigger).toBeDisabled();

  await page.getByTestId("report-bug-submit").click();
  await expect(reportDialog.getByText("Title and description are required")).toBeVisible();
  await page.getByRole("textbox", { name: "Title" }).fill("Keyboard report title");
  await page.getByRole("textbox", { name: "Description" }).fill("Entered report detail");
  await page.keyboard.press("Escape");
  await expect(reportDialog).toHaveCount(0);
  await expect(reportTrigger).toBeFocused();
});
