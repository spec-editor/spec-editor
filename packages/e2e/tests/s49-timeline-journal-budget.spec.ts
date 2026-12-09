import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { readPorts } from "./helpers.js";

/**
 * S49 — SRC-BUG-292: the Timeline asks the journal for the events of all its
 * sources in one call (COM-464), so a fixture with >= 50 sources still sends
 * <= 5 `journal_query` requests and shows a capsule within 10 s. The
 * Timeline is the «Agents» tab of design × dynamic (SCR-010); run × dynamic
 * is the event histogram and has no capsules.
 *
 * @implements COM-464
 * @implements REQ-102
 */
test("S49 SRC-BUG-292 timeline sends <=5 journal_query and shows a capsule", async ({ page }) => {
  const ports = readPorts();
  let journalQueries = 0;
  page.on("request", (r) => {
    if (r.method() === "POST" && /mcp/i.test(r.url()) && (r.postData() ?? "").includes('"journal_query"')) {
      journalQueries++;
    }
  });
  await page.addInitScript(`window.__SPEC_EDITOR_MCP_PORT__=${ports.mcpPort};`);
  await page.goto(`${ports.baseUrl}?time=design&media=dynamic`, { waitUntil: "load", timeout: 90_000 });
  await page.waitForFunction(
    () => (window as unknown as { __specEditor?: { plugins?: { status?: string } } }).__specEditor?.plugins
      ?.status === "ready",
    undefined,
    { timeout: 15_000 },
  );
  await page.getByRole("tab", { name: "Agents" }).or(page.getByRole("button", { name: "Agents" })).first().click();
  await expect(page.getByTestId("timeline-capsule").first()).toBeVisible({ timeout: 10_000 });
  expect(journalQueries).toBeLessThanOrEqual(5);
});
