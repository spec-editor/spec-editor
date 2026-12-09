import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { openView } from "./helpers.js";

/** Real MCP and full page load, reusable against the live project stand.
 * @implements REQ-048
 * @implements WID-084
 */
for (const visit of [1, 2]) {
  test(`Delivery opens its real board within budget, visit ${visit} @delivery-performance`, async ({ page }, testInfo) => {
    let requestedAt = 0;
    page.on("request", (request) => {
      if (request.method() === "POST" && request.url().endsWith("/mcp") &&
          request.postDataJSON()?.params?.name === "delivery_board") requestedAt = Date.now();
    });
    const responsePromise = page.waitForResponse((response) =>
      response.url().endsWith("/mcp") &&
      response.request().postDataJSON()?.params?.name === "delivery_board");
    const started = Date.now();
    await openView(page, "board");
    const response = await responsePromise;
    await response.finished();
    const toolMs = Date.now() - requestedAt;
    const pageMs = Date.now() - started;
    expect(response.status()).toBe(200);
    const json = await response.json();
    const board = JSON.parse(json.result.content[0].text);
    expect(board.lanes.length).toBeGreaterThanOrEqual(7);
    await expect(page.getByTestId("delivery-board")).toBeVisible();
    expect(toolMs, "delivery_board must restore activity instead of replaying all history").toBeLessThan(2500);
    expect(pageMs, "full Delivery page readiness").toBeLessThan(3000);
    await testInfo.attach("delivery-timings", { body: JSON.stringify({ toolMs, pageMs, lanes: board.lanes }), contentType: "application/json" });
    await page.screenshot({ path: testInfo.outputPath("delivery-ready.png") });
  });
}
