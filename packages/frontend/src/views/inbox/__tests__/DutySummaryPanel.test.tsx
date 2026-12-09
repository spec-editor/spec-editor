// @vitest-environment jsdom
/**
 * @implements COM-1924
 *
 * duty summary default range: last 24 hours ending now in local time,
 * submitted as UTC instants.
 */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { DutySummaryPanel } from "../DutySummaryPanel";

const { callToolJson, listTools } = vi.hoisted(() => ({ callToolJson: vi.fn(), listTools: vi.fn() }));
const mcp = vi.hoisted(() => ({ callToolJson: undefined as unknown, listTools: undefined as unknown }));
mcp.callToolJson = callToolJson;
mcp.listTools = listTools;
vi.mock("@/mcp/McpContext", () => ({ useMcp: () => mcp }));
vi.mock("@/mcp/useSseEvents", () => ({ useSseEvents: () => undefined }));
vi.mock("../../kpi/KpiViews", () => ({ OperatorDutyKpis: () => null, StallKpis: () => null }));

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let container: HTMLDivElement;
let root: Root | undefined;

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date("2026-03-10T12:34:56Z"));
  container = document.createElement("div");
  document.body.appendChild(container);
  listTools.mockResolvedValue([{ name: "duty_summary_get" }]);
  callToolJson.mockReset();
  callToolJson.mockResolvedValue({ since: "", until: "", sections: [], marker: "", no_events: true });
});

afterEach(() => {
  act(() => root?.unmount());
  root = undefined;
  container.remove();
  vi.useRealTimers();
});

describe("duty summary default range", () => {
  it("is the last 24h ending now in local time and is submitted in UTC", async () => {
    await act(async () => {
      root = createRoot(container);
      root.render(<DutySummaryPanel />);
    });
    await act(async () => {});
    const field = (id: string) =>
      container.querySelector<HTMLInputElement>(`[data-testid="${id}"]`) ??
      container.querySelector<HTMLInputElement>(`[data-testid="${id}"] input`);
    expect(field("duty-summary-until")?.value).toBe("2026-03-10T15:34");
    expect(field("duty-summary-since")?.value).toBe("2026-03-09T15:34");
    await act(async () => {
      container.querySelector<HTMLButtonElement>('[data-testid="duty-summary-load"]')!.click();
    });
    expect(callToolJson).toHaveBeenCalledWith("duty_summary_get", {
      since: "2026-03-09T12:34:00.000Z",
      until: "2026-03-10T12:34:00.000Z",
    });
  });
});
