import { expect, type Page } from "@playwright/test";
import { test } from "./console-guard.js";
import { mcpCallTool, openElementViewByUrl, readPorts } from "./helpers.js";

/** @implements REQ-193 — AC-5 (@req193-controls) and AC-6 (@req193-routes) exercise the shared e2e fixture and attach visual evidence. */
async function screenshot(page: Page, name: string) {
  const path = test.info().outputPath(`${name}.png`);
  await page.screenshot({ path, fullPage: true });
  await test.info().attach(name, { path, contentType: "image/png" });
}

test("Update explains the incoming model change @req193 @req193-controls @mcp-write-delete", async ({ page }) => {
  await openElementViewByUrl(page, { time: "design", media: "text", view: "diagram" });
  await page.waitForTimeout(15_000);
  const { mcpPort, projectDir } = readPorts();
  const result = JSON.parse(await mcpCallTool(mcpPort, "write_element", {
    // The fixture server requires both identities before accepting a write.
    project_key: "se", project_path: projectDir,
    intent: "create", id: "SRC-193900", aspect: "sources", element_type: "source",
    title: "REQ-193 external model change", content: "A change received while the page is open.",
    status: "draft", derived_from: [],
  }));
  expect(result.status).toBe("ok");
  const update = page.getByRole("button", { name: /Update/ });
  await expect(update).toBeVisible();
  await expect(page.getByText("Model changed since this view loaded.")).toBeVisible();
  await update.hover();
  await expect(page.getByRole("tooltip")).toContainText("latest elements");
  await screenshot(page, "update-explanation");
  await update.click();
  await expect(update).toHaveCount(0);
});

test("Update tooltip says what the button will do @req193 @req193-hover @mcp-write-delete", async ({ page }) => {
  await openElementViewByUrl(page, { time: "design", media: "text", view: "diagram" });
  await page.waitForTimeout(15_000);
  const { mcpPort, projectDir } = readPorts();
  const result = JSON.parse(await mcpCallTool(mcpPort, "write_element", {
    project_key: "se", project_path: projectDir,
    intent: "create", id: "SRC-193901", aspect: "sources", element_type: "source",
    title: "REQ-193 hover model change", content: "A change received while the page is open.",
    status: "draft", derived_from: [],
  }));
  expect(result.status).toBe("ok");
  const update = page.getByRole("button", { name: /Update/ });
  await expect(update).toBeVisible();
  await update.hover();
  await expect(page.getByRole("tooltip")).toContainText("refresh it with the latest elements");
  await screenshot(page, "update-hover-tooltip");
});

test("New element suggests the chosen type's plain prefix @req193 @req193-controls @mcp-write-delete", async ({ page }) => {
  await openElementViewByUrl(page, { time: "design", media: "text", view: "diagram" });
  await page.getByRole("button", { name: "＋ New element", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "New element" });
  await dialog.getByLabel("Aspect", { exact: true }).selectOption("sources");
  await expect(dialog.getByTestId("edit-form-id")).toHaveValue(/^SRC-\d+$/);
  await screenshot(page, "source-id-suggestion");
  await dialog.getByLabel("Aspect", { exact: true }).selectOption("modules");
  await expect(dialog.getByTestId("edit-form-id")).toHaveValue(/^MOD-\d+$/);
  await dialog.getByLabel("Element type", { exact: true }).selectOption("component");
  await expect(dialog.getByTestId("edit-form-id")).toHaveValue(/^COM-\d+$/);
  await dialog.getByTestId("edit-form-id").fill("MOD-custom");
  await dialog.getByLabel("Aspect", { exact: true }).selectOption("sources");
  await expect(dialog.getByTestId("edit-form-id")).toHaveValue("MOD-custom");
});

test("root opens Inbox after another saved view, including browser Back @req193 @req193-routes @mcp-write-delete", async ({ page }) => {
  const { baseUrl, mcpPort } = readPorts();
  await page.addInitScript((port) => {
    (window as unknown as { __SPEC_EDITOR_MCP_PORT__: number }).__SPEC_EDITOR_MCP_PORT__ = port;
    localStorage.setItem("specEditor.viewMode", "run-text");
  }, mcpPort);
  await page.goto(baseUrl);
  await expect(page.getByTestId("view-inbox")).toBeVisible();
  await expect(page).toHaveURL(/view=inbox/);
  await screenshot(page, "root-inbox");
  // A bare root in history must resolve just as a fresh root navigation does.
  await page.evaluate(() => {
    history.replaceState({}, "", "/");
    history.pushState({}, "", "/?view=diagram");
    window.dispatchEvent(new PopStateEvent("popstate"));
  });
  await expect(page).toHaveURL(/view=diagram/);
  await page.goBack();
  await expect(page.getByTestId("view-inbox")).toBeVisible();
  // The explicit Inbox address shows the Inbox, never the Run log.
  await page.goto(`${baseUrl}?view=inbox`);
  await expect(page.getByTestId("view-inbox")).toBeVisible();
  await expect(page).toHaveURL(/view=inbox/);
  await screenshot(page, "inbox-address");
});

for (const width of [1440, 1100]) {
  test(`Model suggestions are visible and clickable while typing at ${width}px @req193 @req193-routes @mcp-write-delete`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    await openElementViewByUrl(page, { time: "design", media: "image", view: "atlas" });
    await expect(page.getByTestId("canvas")).toBeVisible();
    const input = page.locator("input[data-atlas-omnibox]");
    await input.pressSequentially("MOD-1");
    const suggestion = page.locator(".search-results button").filter({ hasText: "Checkout module" });
    await expect(suggestion).toBeVisible();
    // A visible DOM node can still be clipped by the host's scrolling toolbar.
    await suggestion.click({ trial: true, timeout: 3000 });
    await screenshot(page, `atlas-suggestions-${width}`);
    await suggestion.click();
    await expect(input).toHaveValue("");
    await expect(page.getByRole("complementary", { name: "Selection inspector" })).toContainText("MOD-1");
    await input.pressSequentially("Checkout");
    await expect(suggestion).toBeVisible();
    await input.press("Escape");
    await expect(suggestion).toHaveCount(0);
    await expect(input).toHaveValue("Checkout");
  });
}
