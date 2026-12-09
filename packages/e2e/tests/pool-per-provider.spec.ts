import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { openView } from "./helpers.js";

/** @implements WID-071 */
test("Ops marks the active account of each provider @pool-per-provider", async ({ page }, testInfo) => {
  const row = (provider: string, account_id: string, state = "free") => ({
    provider, account_id, state, tariff: 20,
    five_hour_utilization: 0.42, seven_day_utilization: 0.1,
    five_hour_resets_at: null, seven_day_resets_at: null,
    spend: { cost_usd: 1.25 },
    ...(state === "parked" ? {
      park_reason: "session_limit", disabled_until: new Date(Date.now() + 3600_000).toISOString(),
    } : {}),
  });
  const payload = {
    records: [row("claude-code", "main"), row("chatgpt-subscription", "main"), row("claude-code", "backup", "parked")],
    active: [
      { provider: "claude-code", account_id: "main", role: "analyst" },
      { provider: "chatgpt-subscription", account_id: "main", role: "coding" },
    ],
    pool_spend: { cost_usd: 3.75 },
  };
  await page.route("**/mcp", async route => {
    const request = route.request().postDataJSON();
    if (request?.params?.name !== "pool_records_get") return route.continue();
    await route.fulfill({
      status: 200, contentType: "application/json",
      body: JSON.stringify({ jsonrpc: "2.0", id: request.id, result: {
        content: [{ type: "text", text: JSON.stringify(payload) }],
      } }),
    });
  });
  await openView(page, "inbox");
  await page.getByText("System status and usage", { exact: true }).click();
  const panel = page.getByTestId("pool-table-panel");
  await expect(panel.getByTestId("pool-table-row")).toHaveCount(payload.records.length);
  await expect(panel.locator('[data-active="true"]')).toHaveCount(2);
  for (const active of payload.active) {
    const account = panel.getByTestId("pool-table-row").filter({ hasText: active.provider }).filter({ hasText: active.account_id });
    await expect(account).toHaveAttribute("data-active", "true");
    await expect(account.getByTestId("pool-active-marker")).toContainText(active.role);
  }
  const parked = panel.getByTestId("pool-table-row").filter({ hasText: "backup" });
  await expect(parked).toContainText("session_limit");
  await expect(parked).toContainText(/0[01]:[0-5]\d:[0-5]\d/);
  await expect(panel.getByTestId("pool-table-total")).toContainText("3.75");
  await expect(panel).not.toContainText(/access_token|api_key|config_dir/);
  const screenshot = testInfo.outputPath("pool-per-provider.png");
  await panel.screenshot({ path: screenshot });
  await testInfo.attach("pool-per-provider", { path: screenshot, contentType: "image/png" });
});
