// @vitest-environment jsdom
/** @implements WID-071 */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, expect, it, vi } from "vitest";

const { readPool } = vi.hoisted(() => ({ readPool: vi.fn() }));
const mcp = { callToolJson: readPool };
vi.mock("@/mcp/McpContext", () => ({ useMcp: () => mcp }));
vi.mock("@/mcp/useSseEvents", () => ({ useSseEvents: () => undefined }));

import { PoolTablePanel } from "../PoolTablePanel";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
let root: Root | undefined;
let container: HTMLDivElement;

afterEach(() => {
  act(() => root?.unmount());
  container?.remove();
});

it("marks active accounts of both providers and keeps the parked backup's reason and countdown", async () => {
  const row = (provider: string, account_id: string, state = "free") => ({
    provider, account_id, state, tariff: 20,
    five_hour_utilization: 0.42, seven_day_utilization: 0.1,
    spend: { cost_usd: 1.25 },
    ...(state === "parked" ? {
      park_reason: "session_limit", disabled_until: new Date(Date.now() + 3600_000).toISOString(),
    } : {}),
  });
  readPool.mockResolvedValue({
    records: [row("claude-code", "main"), row("chatgpt-subscription", "main"), row("claude-code", "backup", "parked")],
    active: [
      { provider: "claude-code", account_id: "main", role: "analyst" },
      { provider: "chatgpt-subscription", account_id: "main", role: "coding" },
    ],
    pool_spend: { cost_usd: 3.75 },
  });
  container = document.createElement("div");
  document.body.appendChild(container);
  await act(async () => {
    root = createRoot(container);
    root.render(<PoolTablePanel ready />);
  });
  expect(readPool).toHaveBeenCalledWith("pool_records_get", {}, { timeoutMs: 10000 });
  const rows = [...container.querySelectorAll('[data-testid="pool-table-row"]')];
  expect(rows).toHaveLength(3);
  expect(rows.filter(r => r.getAttribute("data-active") === "true")).toHaveLength(2);
  expect(rows[0].textContent).toContain("active (analyst)");
  expect(rows[1].textContent).toContain("active (coding)");
  expect(rows[2].querySelector('[data-testid="pool-active-marker"]')).toBeNull();
  expect(rows[2].textContent).toMatch(/session_limit · 0[01]:[0-5]\d:[0-5]\d/);
  expect(container.textContent).toContain("42%");
  expect(container.querySelector('[data-testid="pool-table-total"]')?.textContent).toContain("3.75");
});
