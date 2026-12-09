import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl } from "./helpers.js";

/**
 * Open the Sources package from Project overview using the real project fixture.
 * Its member count must be in 1..200 and its source element must appear after
 * one drill click, within the two-click budget. Attach the resulting canvas.
 *
 * @implements REQ-184
 */
test("atlas Sources package reveals an element within two clicks from Project overview @atlas-package-depth", async ({ page }, testInfo) => {
  test.setTimeout(120_000);
  await page.setViewportSize({ width: 1440, height: 900 });
  await openElementViewByUrl(page, { time: "design", media: "image", view: "atlas" });
  const canvas = page.getByTestId("canvas");
  await expect(canvas).toBeVisible({ timeout: 30_000 });
  const workspace = page.getByRole("region", { name: "Knowledge canvas" });
  await expect(workspace.getByText("Project overview", { exact: true })).toBeVisible();
  await expect(page.locator("#atlas-toolbar-host").getByRole("toolbar", { name: "Diagram controls" }).getByRole("button", { name: "Back", exact: true })).toBeDisabled();

  const sources = canvas.getByTestId("aspect-sources");
  await expect(sources).toBeVisible({ timeout: 30_000 });
  await expect(sources).toHaveAttribute("data-uml-kind", "package");
  const packageTitle = await sources.locator(".uml-name").innerText();
  const count = sources.locator(".uml-count");
  await expect(count).toHaveText(/^\d+\s+elements$/);
  const memberCount = Number((await count.innerText()).match(/^\d+/)![0]);
  expect(memberCount, "Sources package is nonempty").toBeGreaterThan(0);
  expect(memberCount, "Sources package has at most 200 members").toBeLessThanOrEqual(200);

  await test.step("Open Sources — click 1 of at most 2", async () => {
    await sources.getByRole("button", { name: /^Open / }).click();
    await expect(workspace.locator(".breadcrumbs")).toContainText(packageTitle);
  });

  // Checking the known Sources member prevents another aspect's element from
  // satisfying the assertion, including elements already visible at overview.
  const element = canvas.getByTestId("element-SRC-BUG-1");
  await expect(element).toBeVisible({ timeout: 30_000 });
  await expect(element).toBeInViewport();
  await expect(element).toHaveAttribute("data-source-id", "SRC-BUG-1");
  const screenshot = testInfo.outputPath("atlas-package-depth.png");
  await page.screenshot({ path: screenshot, fullPage: true });
  await testInfo.attach("atlas-package-depth", { path: screenshot, contentType: "image/png" });
});
