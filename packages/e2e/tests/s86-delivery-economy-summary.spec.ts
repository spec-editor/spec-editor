import { expect, type Request } from "@playwright/test";
import { test } from "./console-guard.js";
import { openView, seedDeliveryBoard, SEED_BOARD_LANES } from "./helpers.js";

/** @implements REQ-189 @implements REQ-214 — Delivery's MCP budget without Economy tiles. */
test("Delivery omits Economy tiles and stays within its MCP budget @economy-summary", async ({ page }, testInfo) => {
  await seedDeliveryBoard(page);
  const calls: Array<{ name: string; args: unknown; atMs: number; requestBytes: number; bytes: number }> = [];
  const pending: Promise<void>[] = [];
  const byRequest = new Map<Request, (typeof calls)[number]>();
  const started = Date.now();
  page.on("request", (request) => {
    if (request.method() !== "POST" || !new URL(request.url()).pathname.endsWith("/mcp")) return;
    if (Date.now() - started >= 10_000) return;
    const body = request.postDataJSON();
    const call = {
      name: body.params?.name ?? body.method,
      args: body.params?.arguments ?? body.params,
      atMs: Date.now() - started,
      requestBytes: request.postDataBuffer()?.byteLength ?? 0,
      bytes: 0,
    };
    calls.push(call);
    byRequest.set(request, call);
  });
  page.on("response", (response) => {
    const call = byRequest.get(response.request());
    if (call) pending.push(response.body().then((body) => { call.bytes = body.byteLength; }));
  });

  await openView(page, "board");
  const board = page.getByTestId("delivery-board");
  await expect(board.locator("article.card")).toHaveCount(SEED_BOARD_LANES.reduce((sum, lane) => sum + lane.rows.length, 0));
  const boardVisibleMs = Date.now() - started;
  // The OSS Delivery screen has no Economy tiles: it neither renders them nor reads
  // economy_get (REQ-214).
  await expect(page.getByTestId("delivery-economy-cost-to-confirmed")).toHaveCount(0);
  await expect(page.getByTestId("delivery-economy-autonomy")).toHaveCount(0);

  await page.waitForTimeout(Math.max(0, 10_000 - (Date.now() - started)));
  await Promise.all(pending);
  const repeatedCalls = calls.filter((call, i) => calls.slice(0, i).some(
    (earlier) => earlier.name === call.name && JSON.stringify(earlier.args) === JSON.stringify(call.args),
  ));
  // Keep the first-load calls and byte counts as evidence for the payload budget.
  await testInfo.attach("delivery-first-10s", {
    body: JSON.stringify({ boardVisibleMs,
      totalMcpBytes: calls.reduce((sum, call) => sum + call.requestBytes + call.bytes, 0),
      economyBytes: calls.filter((call) => call.name === "economy_get").reduce((sum, call) => sum + call.bytes, 0), repeatedCalls, calls }, null, 2),
    contentType: "application/json",
  });
  expect(calls.filter((call) => call.name === "delivery_board")).toEqual(expect.arrayContaining([
    expect.objectContaining({ args: { window: "24h" } }),
  ]));
  expect(calls.filter((call) => call.name === "economy_get"), "Delivery does not request Economy data").toHaveLength(0);
  expect(calls.reduce((sum, call) => sum + call.requestBytes + call.bytes, 0), "first-10s MCP payload").toBeLessThan(500_000);
});
