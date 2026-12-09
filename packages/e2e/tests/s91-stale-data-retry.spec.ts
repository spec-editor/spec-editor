import { expect, type Route } from "@playwright/test";
import { test } from "./console-guard.js";
import { deleteElementCard, mcpCallTool, openElementViewByUrl, readPorts, seedElementCard } from "./helpers.js";

/**
 * S91 — a slow or failed screen read keeps the last data with its update
 * time, retries by itself, and shows one message (CON-152).
 *
 * @implements CON-152
 * @implements WID-079
 */
test.beforeAll(async () => {
  await seedElementCard(readPorts().mcpPort);
});

test.afterAll(async () => {
  await deleteElementCard(readPorts().mcpPort);
});

test("S91 CON-152 failed card read keeps data, retries by itself, shows one message @stale-data-retry @mcp-write-delete", async ({ page }, testInfo) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  const { mcpPort } = readPorts();
  let failing = false;
  let failedReads = 0;
  await page.route("**/mcp", async (route: Route) => {
    let body: { id?: number; params?: { name?: string } } | undefined;
    try {
      body = route.request().postDataJSON();
    } catch {
      body = undefined;
    }
    if (!failing || body?.params?.name !== "load_card") return route.continue();
    failedReads += 1;
    await new Promise((r) => setTimeout(r, 300));
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ jsonrpc: "2.0", id: body.id, result: { content: [{ type: "text", text: JSON.stringify({ error: "delayed read failed" }) }] } }),
    });
  });

  await openElementViewByUrl(page, { elementId: "COM-1000", time: "design", media: "text", viewTestId: "element-design-text" });
  const prose = page.getByTestId("element-design-text-prose").first();
  await expect(prose).toContainText("ensure_mcp_json");
  await expect(page.getByTestId("screen-read-message")).toHaveCount(0);

  // The element changes, the card re-reads it, and the read fails.
  failing = true;
  const written = await mcpCallTool(mcpPort, "write_element", { intent: "update", id: "COM-1000", aspect: "modules", element_type: "component", parent: "MOD-003", derived_from: ["SRC-BUG-397"], content: "The extension calls `ensure_mcp_json` on activation, second revision." });
  expect(written, "the update is accepted").not.toMatch(/"status":\s*"error"/);
  const message = page.getByTestId("screen-read-message");
  await expect.poll(() => failedReads, { message: "the changed element is re-read", timeout: 15_000 }).toBeGreaterThan(0);
  await expect(message).toHaveCount(1, { timeout: 15_000 });
  await expect(page.getByTestId("screen-read-updated-at")).toBeVisible();
  await expect(prose).toContainText("ensure_mcp_json");
  // One message for the screen; no section carries its own error or Retry.
  await expect(page.getByTestId("design-section-error")).toHaveCount(0);
  await expect(page.getByTestId("design-section-retry")).toHaveCount(0);
  await testInfo.attach("stale-data", { body: await page.screenshot(), contentType: "image/png" });

  // It retries by itself: more than one failed read without any click, then the fresh answer replaces the stale data.
  await expect.poll(() => failedReads, { timeout: 15_000 }).toBeGreaterThan(1);
  failing = false;
  await expect(message).toHaveCount(0, { timeout: 15_000 });
  await expect(prose).toContainText("second revision");
});
