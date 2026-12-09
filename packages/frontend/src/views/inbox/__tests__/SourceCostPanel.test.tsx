// @vitest-environment jsdom
/**
 * @implements COM-420
 *
 * The Ops source list shows the server's account as-is: server order,
 * visible fields and marks, real zeros versus no data, and an explicit
 * empty-data notice.
 */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { SourceCostPanel } from "../SourceCostPanel";

const { callToolJson, listTools } = vi.hoisted(() => ({
  callToolJson: vi.fn(),
  listTools: vi.fn(),
}));

const mcp = vi.hoisted(() => ({ callToolJson: undefined as unknown, listTools: undefined as unknown }));
mcp.callToolJson = callToolJson;
mcp.listTools = listTools;
vi.mock("@/mcp/McpContext", () => ({ useMcp: () => mcp }));
vi.mock("@/mcp/useSseEvents", () => ({ useSseEvents: () => undefined }));

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let container: HTMLDivElement;
let root: Root | undefined;

async function mount(sources: unknown[]) {
  callToolJson.mockResolvedValue({ sources });
  await act(async () => {
    root = createRoot(container);
    root.render(<SourceCostPanel />);
  });
  await act(async () => {});
}

const rowCells = (row: Element) => Array.from(row.querySelectorAll("td")).map((td) => td.textContent);

beforeEach(() => {
  container = document.createElement("div");
  document.body.appendChild(container);
  listTools.mockResolvedValue([{ name: "source_cost_get" }]);
  callToolJson.mockReset();
});

afterEach(() => {
  act(() => root?.unmount());
  root = undefined;
  container.remove();
});

describe("SourceCostPanel (COM-420)", () => {
  it("renders rows in the server's order with fields and marks, without re-sorting", async () => {
    await mount([
      { source_id: "S-B", spent_usd: 5, failures: 3, waiting: 2, exceeded: true, withdrawn: true },
      { source_id: "S-A", spent_usd: 12.5, failures: 0, waiting: 1, exceeded: false, withdrawn: false },
    ]);
    const rows = container.querySelectorAll('[data-testid="source-cost-row"]');
    expect(rows).toHaveLength(2);
    expect(rowCells(rows[0])).toEqual(["S-B", "5.00", "3", "2", "threshold exceeded · withdrawn from the feed"]);
    expect(rowCells(rows[1])).toEqual(["S-A", "12.50", "0", "1", ""]);
    expect(rows[0].querySelector('[data-testid="source-cost-exceeded"]')).not.toBeNull();
    expect(rows[0].querySelector('[data-testid="source-cost-withdrawn"]')).not.toBeNull();
    expect(rows[1].querySelector('[data-testid="source-cost-exceeded"]')).toBeNull();
    expect(container.querySelector('[data-testid="source-cost-empty"]')).toBeNull();
  });

  it("shows a source without attempts as real zeros, not as no data", async () => {
    await mount([{ source_id: "S-0", spent_usd: 0, failures: 0, waiting: 0, exceeded: false, withdrawn: false }]);
    const row = container.querySelector('[data-testid="source-cost-row"]')!;
    expect(rowCells(row)).toEqual(["S-0", "0.00", "0", "0", ""]);
    expect(container.querySelector('[data-testid="source-cost-empty"]')).toBeNull();
  });

  it("shows an explicit no-data notice when there are no accounts", async () => {
    await mount([]);
    expect(container.querySelector('[data-testid="source-cost-empty"]')?.textContent).toContain("No data");
    expect(container.querySelector('[data-testid="source-cost-table"]')).toBeNull();
  });
});
