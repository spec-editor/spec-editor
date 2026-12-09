import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { openView, readPorts } from "./helpers.js";

/**
 * S88 — a plugin's `.wasm` asset (the `e2e-wasm` fixture plugin global-setup
 * registers, fixtures/wasm-plugin) is fetched by the browser from the MCP
 * origin with `Content-Type: application/wasm` and CORS headers;
 * `WebAssembly.compileStreaming` only accepts that type.
 *
 * @implements COM-1509
 */
test("S88 a plugin .wasm asset is served as application/wasm @plugin-wasm-asset", async ({ page }) => {
  await openView(page, "trace");
  const { mcpPort } = readPorts();
  const url = `http://127.0.0.1:${mcpPort}/plugins/e2e-wasm/ui/engine.wasm`;

  const result = await page.evaluate(async (u) => {
    const res = await fetch(u);
    const type = res.headers.get("Content-Type");
    const module = await WebAssembly.compileStreaming(res);
    return { status: res.status, type, compiled: module instanceof WebAssembly.Module };
  }, url);

  expect(result).toEqual({ status: 200, type: "application/wasm", compiled: true });
});
