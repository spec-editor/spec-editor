import type { Page, Route } from "@playwright/test";
import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { readPorts } from "./helpers.js";

/**
 * S42 — Agents Log tab: LLM call logs of the selected agent (WID-034).
 *
 * The fixture project has no LLM run logs, so the agent list (SSE `/events`)
 * and the one MCP call the tab makes (`spec_editor_system` / `task_log` with
 * an `agent`) are answered with fixed data; everything else goes to the real
 * server.
 *
 * @implements WID-034
 */

const RUNS = [
  {
    role: "analysis-coordinator",
    agent: "analysis-coordinator",
    run_id: "run-001",
    task_id: "T1",
    model: "model-x",
    ts: "2026-01-01T00:00:00Z",
    attempt: 2,
    attempts: 2,
    validation_errors: true,
    cost: 0.25,
  },
];

const ATTEMPTS = [
  {
    attempt: 1,
    prompt: { system: "SYS-PROMPT", user: "USER-PROMPT" },
    response: "RESP-TEXT",
    validation_errors: ["bad-field"],
    usage: { total_tokens: 3 },
    cost: 0.25,
  },
];

function journalEvent(seq: number, agent: string): string {
  const data = { seq, kind: "tool/call", ts: `2026-01-01T00:00:0${seq}Z`, elements: [], agent, payload: { tool_name: "x" } };
  return `event: journal_event\ndata: ${JSON.stringify(data)}\n\n`;
}

async function mockLogs(page: Page): Promise<void> {
  await page.route("**/events", (route: Route) =>
    route.fulfill({
      status: 200,
      contentType: "text/event-stream",
      body: `event: connected\ndata: {}\n\n${journalEvent(1, "analysis-coordinator")}${journalEvent(2, "tester")}`,
    }),
  );
  await page.route("**/mcp", async (route: Route) => {
    let body: { id?: number; params?: { name?: string; arguments?: Record<string, string> } } | undefined;
    try {
      body = route.request().postDataJSON();
    } catch {
      body = undefined;
    }
    const args = body?.params?.arguments;
    if (body?.params?.name !== "spec_editor_system" || args?.command !== "task_log" || !args.agent) {
      await route.continue();
      return;
    }
    const payload =
      args.agent !== "analysis-coordinator"
        ? { llm_runs: [] }
        : args.run_id
          ? { llm_attempts: ATTEMPTS }
          : { llm_runs: RUNS };
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        jsonrpc: "2.0",
        id: body.id,
        result: { content: [{ type: "text", text: JSON.stringify(payload) }] },
      }),
    });
  });
}

test("S42 agent log tab lists runs, attempts and the empty state @agent-log-tab", async ({ page }) => {
  await mockLogs(page);
  const ports = readPorts();
  await page.addInitScript(`window.__SPEC_EDITOR_MCP_PORT__=${ports.mcpPort};`);
  await page.goto(`${ports.baseUrl}?view=workspace&tab=agents`, { waitUntil: "load", timeout: 90_000 });
  await page.waitForFunction(
    () => (window as unknown as { __specEditor?: { plugins?: { status?: string } } }).__specEditor?.plugins?.status === "ready",
    undefined,
    { timeout: 15_000 },
  );
  await page.locator('[data-testid="workspace-panel-agents"]').waitFor({ state: "visible", timeout: 15_000 });
  const select = page.locator('[data-testid="agents-log-agent-filter"]');
  await expect(select.locator('option[value="analysis-coordinator"]')).toHaveCount(1);

  await select.selectOption("analysis-coordinator");
  const tab = page.locator('[data-spec-id="WID-034"]');
  const row = tab.locator('[data-run-id="run-001"]');
  await expect(row).toBeVisible();
  await expect(row).toContainText("model-x");
  await expect(row).toContainText("#2/2");
  await expect(row).toContainText("0.25");

  await row.locator("button").click();
  const attempt = tab.locator('[data-testid="llm-attempt"]');
  await expect(attempt).toContainText("SYS-PROMPT");
  await expect(attempt).toContainText("USER-PROMPT");
  await expect(attempt).toContainText("RESP-TEXT");
  await expect(attempt).toContainText("bad-field");

  await select.selectOption("tester");
  await expect(page.locator('[data-testid="llm-runs-empty"]')).toBeVisible();
  await expect(page.locator('[data-testid="llm-run-row"]')).toHaveCount(0);
});
