import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { readPorts } from "./helpers.js";

/**
 * The page served by `spec-editor ui` calls only the MCP port injected into it
 * (`window.__SPEC_EDITOR_MCP_PORT__`): the stand's UI reaches its own green MCP
 * server and never the live blue 8088 unless that is its own port.
 *
 * @implements COM-1735
 * @implements REQ-115
 * @implements REQ-262
 */
test("spec-editor ui mcp calls go to the injected port only", async ({ page }) => {
  const { mcpPort, frontendPort, baseUrl } = readPorts();
  const mcpPorts = new Set<number>();
  page.on("request", (request) => {
    const url = new URL(request.url());
    if (url.hostname === "127.0.0.1" && /^\/(mcp|api|events)/.test(url.pathname) && url.port) {
      mcpPorts.add(Number(url.port));
    }
  });

  // The core dashboard is enough to exercise MCP. Plugin discovery is an
  // independent request and must not gate this transport assertion.
  await page.addInitScript((port) => { (window as unknown as { __SPEC_EDITOR_MCP_PORT__: number }).__SPEC_EDITOR_MCP_PORT__ = port; }, mcpPort);
  const mcpResponse = page.waitForResponse((response) => {
    const url = new URL(response.url());
    return url.hostname === "127.0.0.1" && Number(url.port) === mcpPort && url.pathname === "/mcp"
      && response.request().method() === "POST";
  });
  await page.goto(`${baseUrl}?view=diagram&time=design&media=text`, { waitUntil: "load" });
  await expect(page.getByTestId("view-diagram")).toBeVisible();
  expect((await mcpResponse).ok()).toBe(true);

  expect(await page.evaluate(() => (window as unknown as { __SPEC_EDITOR_MCP_PORT__?: number }).__SPEC_EDITOR_MCP_PORT__)).toBe(mcpPort);
  expect([...mcpPorts]).toContain(mcpPort);
  for (const port of mcpPorts) {
    expect([mcpPort, frontendPort]).toContain(port);
  }
  if (mcpPort !== 8088) expect(mcpPorts.has(8088)).toBe(false);
});
