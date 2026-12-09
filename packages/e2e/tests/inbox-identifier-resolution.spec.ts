import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { readPorts } from "./helpers.js";

/** @implements COM-580 @implements REQ-073
 * Reproduce SRC-BUG-529 through the actual Inbox and MCP transport: hidden
 * history must not trigger existence reads, and opening a question is lazy.
 */
for (const viewport of [{ width: 1440, height: 900 }, { width: 1024, height: 768 }]) {
  test(`Inbox resolves identifiers without a historical read burst at ${viewport.width} @inbox-identifier-resolution`, async ({ page }, testInfo) => {
    await page.setViewportSize(viewport);
    const known = "COM-529000";
    const unknown = "COM-529999";
    const fullText = `Full question details refer to ${known} and ${unknown}.`;
    const history = Array.from({ length: 200 }, (_, index) => ({
      id: `Q-HISTORY-${index}`,
      question: `Historical validator question COM-${600000 + index} SRC-BUG-${600000 + index}`,
      status: "answered",
      audience: index % 2 ? "owner" : "team",
      truncated: true,
      agent: "validator",
    }));
    const calls: Array<{ name: string; args: Record<string, unknown> }> = [];
    await page.route("**/mcp", async (route) => {
      if (route.request().method() !== "POST") return route.continue();
      const request = route.request().postDataJSON();
      if (request.method !== "tools/call") return route.continue();
      const name = request.params.name as string;
      const args = request.params.arguments as Record<string, unknown>;
      calls.push({ name, args });
      let answer: unknown;
      if (name === "inbox") answer = {
        open_count: 1, open_count_owner: 0, open_count_team: 1,
        questions: [...history, {
          id: "Q-529000", question: `Review ${known} and ${unknown}?`,
          status: "open", audience: "team", truncated: true, agent: "validator",
        }],
      };
      else if (name === "get_question") answer = { question: { id: args.question_id, question: fullText } };
      else if (name === "list_all_elements") answer = { elements: [{
        id: known, title: "Inbox identifier resolution", aspect: "architecture",
        element_type: "component", status: "confirmed", children: [], relationships: {},
      }] };
      else if (name === "read_element") answer = {
        id: args.element_id, title: "Inbox identifier resolution", aspect: "architecture",
        element_type: "component", status: "confirmed", children: [], relationships: {}, content: "Opened element details",
      };
      else return route.continue();
      await route.fulfill({
        contentType: "application/json",
        body: JSON.stringify({ jsonrpc: "2.0", id: request.id, result: { content: [{ type: "text", text: JSON.stringify(answer) }] } }),
      });
    });
    const { baseUrl, mcpPort } = readPorts();
    await page.addInitScript((port) => { (window as unknown as { __SPEC_EDITOR_MCP_PORT__: number }).__SPEC_EDITOR_MCP_PORT__ = port; }, mcpPort);
    await page.goto(`${baseUrl}?view=inbox`);
    const view = page.locator('[data-testid="view-inbox"]');
    const rows = view.locator('.owner-inbox-screen-row');
    await expect(view).toBeVisible();
    await expect(page.locator('[data-testid="inbox-owner-count"]')).toContainText("0");
    // The team chip is the WID-046 filter-bar control: present, but unchecked, so team rows stay unlisted.
    await expect(view.locator('.inbox-filter-bar [data-testid="inbox-team-chip"] input')).not.toBeChecked();
    await expect(rows).toHaveCount(0);
    // Wait for the lightweight response and the next paint so effects have run.
    await expect.poll(() => calls.filter((call) => call.name === "list_all_elements").length).toBe(1);
    await page.evaluate(() => new Promise<void>((resolve) => requestAnimationFrame(() => requestAnimationFrame(() => resolve()))));
    expect(calls.filter((call) => ["read_element", "get_question"].includes(call.name))).toEqual([]);
    await page.screenshot({ path: testInfo.outputPath(`owner-empty-${viewport.width}.png`) });

    await testInfo.attach("identifier-network-calls", { body: JSON.stringify(calls, null, 2), contentType: "application/json" });
  });
}
