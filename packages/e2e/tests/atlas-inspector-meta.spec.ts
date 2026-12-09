import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { mcpCallTool, openElementViewByUrl, readPorts } from "./helpers.js";

/**
 * Atlas inspector shows when and by whom the element was created and last changed,
 * and no View statistics block.
 *
 * @implements REQ-208
 */
// Other specs edit MOD-1. Give this scenario its own real, attributed journal history.
const ELEMENT = "INSPECTOR-META-1";
test.beforeAll(async () => {
  const { mcpPort } = readPorts();
  const create = JSON.parse(await mcpCallTool(mcpPort, "write_element", {
    intent: "create", id: ELEMENT, aspect: "modules", element_type: "module",
    title: "Inspector metadata seed", derived_from: [],
  }, { agentRole: "analytic-1" }));
  expect(create.status, JSON.stringify(create)).toBe("ok");
  const update = JSON.parse(await mcpCallTool(mcpPort, "write_element", {
    intent: "update", id: ELEMENT, title: "Inspector metadata changed",
  }, { agentRole: "coder-1" }));
  expect(update.status, JSON.stringify(update)).toBe("ok");
});
test.afterAll(async () => {
  await mcpCallTool(readPorts().mcpPort, "delete_element", { element_id: ELEMENT, force: true });
});

test("Inspector shows created and last changed with time and author @atlas-inspector-meta @mcp-write-delete", async ({ page }) => {
  test.setTimeout(180_000);
  await page.setViewportSize({ width: 1440, height: 900 });
  await openElementViewByUrl(page, { elementId: ELEMENT, time: "design", media: "image", view: "atlas" });
  await expect(page.getByTestId("canvas")).toBeVisible({ timeout: 30_000 });
  const inspector = page.getByRole("complementary", { name: "Selection inspector" });
  await expect(inspector).toContainText(ELEMENT);
  const history = inspector.getByTestId("inspector-history");
  await expect(history).toBeVisible({ timeout: 15_000 });
  await expect(history.locator("dt")).toHaveText(["Created", "Last changed"]);
  const values = history.locator("dd");
  for (let i = 0; i < 2; i++) {
    await expect(values.nth(i)).toHaveText(/\S+ · \S+/);
    await expect(values.nth(i)).not.toContainText("unknown");
    await expect(values.nth(i)).not.toContainText("not recorded");
  }
  await expect(values.nth(0)).toContainText("analytic-1");
  await expect(values.nth(1)).toContainText("coder-1");
  await expect(inspector).not.toContainText(/View statistics/i);
  const path = test.info().outputPath("inspector-meta.png");
  await page.screenshot({ path, fullPage: true });
  await test.info().attach("inspector-meta", { path, contentType: "image/png" });
});
