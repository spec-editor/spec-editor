import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { mcpHeaders, openElementViewByUrl, readPorts } from "./helpers.js";

/**
 * Atlas inspector Content tab shows the element body at once, with no extra click.
 *
 * @implements REQ-210
 */
test("Content tab shows the element body on opening @atlas-inspector-content", async ({ page }) => {
  test.setTimeout(180_000);
  await page.setViewportSize({ width: 1440, height: 900 });
  const served = await fetch(`http://127.0.0.1:${readPorts().mcpPort}/api/model/element/SRC-BP-001`, { headers: mcpHeaders() });
  const known = ((await served.json()) as { text: string }).text.trim().split("\n")[0].trim();
  expect(known).not.toBe("");
  await openElementViewByUrl(page, { time: "design", media: "image", view: "atlas" });
  await expect(page.getByTestId("canvas")).toBeVisible({ timeout: 30_000 });
  const input = page.locator("input[data-atlas-omnibox]");
  await input.pressSequentially("SRC-BP-001");
  await page.locator(".search-results button").filter({ hasText: "customer discount" }).click();
  const inspector = page.getByRole("complementary", { name: "Selection inspector" });
  await expect(inspector).toContainText("SRC-BP-001");
  await inspector.getByRole("tab", { name: "Content" }).click();
  const body = inspector.locator("pre.markdown-content");
  await expect(body).toBeVisible({ timeout: 15_000 });
  await expect(body).toContainText(known);
  await expect(body).not.toHaveText("No body content.");
  const path = test.info().outputPath("inspector-content.png");
  await page.screenshot({ path, fullPage: true });
  await test.info().attach("inspector-content", { path, contentType: "image/png" });
});

test("Content tab of an element without a body is empty @atlas-inspector-content-empty", async ({ page }) => {
  test.setTimeout(180_000);
  await page.setViewportSize({ width: 1440, height: 900 });
  const base = `http://127.0.0.1:${readPorts().mcpPort}/api/model`;
  const snapshot = (await (await fetch(`${base}/snapshot`, { headers: mcpHeaders() })).json()) as { elements: Array<{ id: string }> };
  let id = "";
  for (const el of snapshot.elements) {
    const detail = (await (await fetch(`${base}/element/${encodeURIComponent(el.id)}`, { headers: mcpHeaders() })).json()) as { text?: string };
    if (!(detail.text ?? "").trim()) { id = el.id; break; }
  }
  expect(id, "fixture has an element without a body").not.toBe("");
  await openElementViewByUrl(page, { time: "design", media: "image", view: "atlas" });
  await expect(page.getByTestId("canvas")).toBeVisible({ timeout: 30_000 });
  await page.locator("input[data-atlas-omnibox]").pressSequentially(id);
  await page.locator(".search-results button").filter({ hasText: id }).first().click();
  const inspector = page.getByRole("complementary", { name: "Selection inspector" });
  await expect(inspector).toContainText(id);
  await inspector.getByRole("tab", { name: "Content" }).click();
  await expect(inspector.locator("pre.markdown-content")).toHaveText("", { timeout: 15_000 });
  const path = test.info().outputPath("inspector-content-empty.png");
  await page.screenshot({ path, fullPage: true });
  await test.info().attach("inspector-content-empty", { path, contentType: "image/png" });
});
