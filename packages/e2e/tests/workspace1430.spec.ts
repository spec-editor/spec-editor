import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { openWorkspace } from "./helpers.js";

/**
 * SRC-BUG-1430: Workspace shows its own content inside the app, without a
 * second app bar, a second Inbox or a second breakpoint widget. Opens the
 * screen, clicks inside it, counts the shell chrome, checks the console and
 * attaches a screenshot.
 * @implements REQ-404
 */
test("Workspace has one app bar, one Inbox and one breakpoint widget @workspace1430", async ({ page }) => {
  const errors: string[] = [];
  page.on("console", message => { if (message.type() === "error") errors.push(message.text()); });
  page.on("pageerror", error => errors.push(error.message));

  await openWorkspace(page);
  const workspace = page.getByTestId("view-workspace");
  await expect(workspace).toBeVisible();

  // Real input inside Workspace: switch through its tabs.
  for (const tab of ["files", "agents", "remote"]) {
    const button = page.getByTestId(`workspace-tab-${tab}`);
    await button.click();
    await expect(button).toHaveAttribute("aria-selected", "true");
  }
  await workspace.getByTestId("workspace-purpose").click();

  await expect(page.locator('[data-spec-id="WID-056"]')).toHaveCount(1);
  await expect(page.getByTestId("axis-inbox-tile")).toHaveCount(1);
  await expect(page.getByTestId("breakpoint-button")).toHaveCount(1);
  // Nothing of the shell chrome is nested inside Workspace itself.
  await expect(workspace.locator('[data-spec-id="WID-056"], [data-testid="axis-inbox-tile"], [data-testid="breakpoint-button"]')).toHaveCount(0);

  await test.info().attach("workspace.png", { body: await page.screenshot({ animations: "disabled" }), contentType: "image/png" });
  expect(errors, "no console errors or uncaught exceptions").toEqual([]);
});
